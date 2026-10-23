"""
Роль «Покупатель». Каталог (город → категория → подкатегория → список),
поиск с include/exclude, карточка объявления, ретрансляция продавцу.
"""
import logging
from typing import Optional

from config import LISTINGS_PER_PAGE, ADMIN_USER_ID
from max_api import MaxAPI
from models import (
    get_active_channels,
    get_root_categories,
    get_subcategories,
    get_category_path,
    get_category_descendants,
    get_channel,
    get_user,
    get_user_profile_link,
    get_listing,
    get_listing_photos,
    get_listing_channel_ids,
    search_listings_in_channel,
    search_listings_across_channels,
    search_listings_fuzzy,
    trigrams_available,
    count_search_listings,
    count_listings_across_channels,
    get_or_create_dialog,
    save_message,
    create_report,
    count_new_reports,
    pause_listing,
    log_action,
    REPORT_REASONS,
)
from keyboards import (
    kb_cities_for_buyer,
    kb_categories_with_search,
    kb_catalog_listing,
    kb_similar_listings,
    kb_report_reasons,
    kb_back,
    inline_kb,
)
from utils import fsm
from utils import audit
from utils import notify
from utils.fsm import S
from utils.search_parser import parse_search_query
from utils.common import (
    bot_deep_link,
    extract_phone,
    extract_profile_link,
    fmt_price,
    phone_list,
    photos_to_attachments,
    promo_status_line,
    send_new,
    edit,
    render,
    replace_screen,
    seller_profile_link,
    truncate,
)

logger = logging.getLogger("bot.buyer")

# Сколько независимых жалоб скрывает объявление автоматически.
REPORTS_TO_PAUSE = 3


def _extract_source_chat_id(callback: dict) -> Optional[int]:
    """Достаёт chat_id канала из callback, если он там есть.

    В MAX Bot API у объекта Message нет поля chat — канал/чат это recipient.chat_id.
    """
    message = callback.get("message") or {}
    raw = (message.get("recipient") or {}).get("chat_id")
    if raw is None:
        raw = (message.get("chat") or {}).get("chat_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# ==================== Экраны ====================

async def _render_city_screen(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    cities = [c for c in get_active_channels() if c["is_active"] and not c["is_paused"]]
    if not cities:
        # Плашка-предупреждение отдельно, меню с кнопками — в живом экране
        from handlers import menu as menu_handler

        await menu_handler.show_warning_with_menu(
            user_id, api, msg_id,
            "📂 Каталог\n\n⚠️  Пока нет активных городов.\n"
            "Как только администратор добавит город, каталог заработает.",
        )
        return
    kb = kb_cities_for_buyer(cities)
    await render(user_id, api, msg_id, "Каталог объявлений. Выбери город:", kb)


async def _render_category_screen(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    _, data, _ = fsm.get_state(user_id)
    channel_id = data.get("city_channel_id")
    channel = get_channel(channel_id) if channel_id else None
    city_name = channel["city"] if channel else "?"
    cats = get_root_categories()
    if not cats:
        await render(user_id, api, msg_id, "⚠️  Категории ещё не настроены.", kb_back())
        return
    fsm.update_data(user_id, cat_path=[])
    fsm.set_state(user_id, S.BUYER_CATEGORY)
    kb = kb_categories_with_search(cats, city_id=channel_id or 0)
    await render(user_id, api, msg_id, f"📍  {city_name}\nВыбери категорию:", kb)


async def _render_subcategory_screen(
    user_id: int, api: MaxAPI, msg_id: Optional[str], parent_id: int
) -> None:
    """Показывает элементы выбранного уровня дерева категорий.

    Пока у узла есть дети — показываем их (видно, что внутри). Плюс кнопка «всё
    в разделе», чтобы смотреть объявления всего узла, не спускаясь до листьев.
    """
    _, data, _ = fsm.get_state(user_id)
    channel = get_channel(data.get("city_channel_id"))
    city_name = channel["city"] if channel else "?"

    subs = get_subcategories(parent_id)
    if not subs:
        # Лист дерева — сразу к списку объявлений этой категории
        fsm.update_data(user_id, subcategory_id=parent_id, page=0)
        fsm.set_state(user_id, S.BUYER_LIST)
        await _render_list_screen(user_id, api, msg_id)
        return

    rows = [
        [(f"📂  {(c['emoji'] or '')} {c['name']}".strip(), f"buyer_subcat:{c['category_id']}")]
        for c in subs
    ]
    rows.append([("📋 Всё в этом разделе", f"buyer_all:{parent_id}")])
    rows.append([("⬅️  Назад", "buyer_back"), ("🔍 Поиск по словам", "buyer_search")])

    crumbs = " → ".join(node["name"] for node in get_category_path(parent_id))
    await render(user_id, api, msg_id, f"📍  {city_name} / {crumbs}:", inline_kb(rows))


def _build_list_keyboard(listings: list, page: int, total: int) -> dict:
    rows: list = []
    for l in listings:
        # Платные объявления и так стоят первыми (is_promoted DESC) — огонёк объясняет
        # покупателю, почему они сверху, и делает подъём заметным там, где он действует
        mark = "🔥 " if l.get("is_promoted") else ""
        label = f"{mark}📦 {truncate(l['title'])} — {fmt_price(l.get('price'))}"
        rows.append([(label, f"buyer_card:{l['listing_id']}")])

    nav: list = []
    if page > 0:
        nav.append(("⬅️  Назад", f"page:{page - 1}"))
    if (page + 1) * LISTINGS_PER_PAGE < total:
        nav.append(("Вперёд ➡️ ", f"page:{page + 1}"))
    if nav:
        rows.append(nav)

    rows.append([("⬅️  Назад", "buyer_back_sub"), ("🔍 Поиск", "buyer_search")])
    return inline_kb(rows)


async def _render_list_screen(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    _, data, _ = fsm.get_state(user_id)
    channel_id = data.get("city_channel_id")
    category_id = data.get("subcategory_id") or data.get("category_id")
    search_words = data.get("search_words")
    exclude_words = data.get("exclude_words")
    page = data.get("page", 0)

    is_search = bool(search_words or exclude_words)
    if is_search:
        # Поиск по словам — по всему городу, а не внутри случайно открытого раздела
        category_id = None

    subtree = bool(data.get("subtree"))
    # «Всё в разделе»: объявления самого узла и всех вложенных категорий
    subtree_ids = (
        get_category_descendants(category_id)
        if subtree and category_id and not is_search else None
    )

    if channel_id:
        total = count_search_listings(
            channel_id, category_id, search_words, exclude_words, category_ids=subtree_ids
        )
        listings = search_listings_in_channel(
            channel_id, category_id, search_words, exclude_words,
            limit=LISTINGS_PER_PAGE, offset=page * LISTINGS_PER_PAGE,
            category_ids=subtree_ids,
        )
    else:
        # Город ещё не выбран (например, поиск прямо с экрана городов) — ищем везде
        total = count_listings_across_channels(
            category_id, search_words, exclude_words, category_ids=subtree_ids
        )
        listings = search_listings_across_channels(
            category_id, search_words, exclude_words,
            limit=LISTINGS_PER_PAGE, offset=page * LISTINGS_PER_PAGE,
            category_ids=subtree_ids,
        )

    if is_search:
        # Видно в логе: какие слова и город реально использованы и сколько нашлось.
        # Без этой строки «ничего не найдено» невозможно отличить от пустого каталога.
        logger.info(
            "Поиск: words=%r exclude=%r channel=%r category=%r city_found=%s total=%s",
            search_words, exclude_words, channel_id, category_id, len(listings), total,
        )

    channel = get_channel(channel_id) if channel_id else None
    city_name = channel["city"] if channel else "?"

    fuzzy_used = False
    worldwide_used = False
    if not listings and is_search and channel_id:
        # Ничего в этом городе — ищем по всем городам: объявление могло быть
        # опубликовано в другом канале, а человек этого не знает
        try:
            total = count_listings_across_channels(None, search_words, exclude_words)
            listings = search_listings_across_channels(
                None, search_words, exclude_words,
                limit=LISTINGS_PER_PAGE, offset=page * LISTINGS_PER_PAGE,
            )
            worldwide_used = bool(listings)
            logger.info("Поиск: в этом городе пусто, по всем городам — %s", len(listings))
        except Exception:
            logger.exception("Не удалось выполнить поиск по всем городам")
            listings, total = [], 0

    if not listings and is_search and trigrams_available():
        # Обычный поиск пуст — пробуем прощение опечаток через триграммы
        try:
            listings = search_listings_fuzzy(
                channel_id, search_words or [], exclude_words,
                limit=LISTINGS_PER_PAGE, offset=page * LISTINGS_PER_PAGE,
                category_ids=subtree_ids, category_id=category_id,
            )
            total = len(listings)
            fuzzy_used = bool(listings)
        except Exception:
            logger.exception("Не удалось выполнить поиск с опечатками")
            listings = []

    if not listings:
        if is_search:
            text = "🔍 Ничего не нашлось. Попробуй другое слово или убери уточнения."
        elif subtree:
            text = "Пока нет объявлений в этом разделе."
        else:
            text = "Пока нет объявлений в этой подкатегории."
        await render(user_id, api, msg_id, text, kb_back())
        return

    if is_search:
        if fuzzy_used:
            where = f"📍  {city_name} / "
        elif worldwide_used:
            where = "🔍 Нашлось в других городах / "
        else:
            where = f"📍  {city_name} / " if channel_id else "🔍 Поиск по всем городам / "
        hint = " (похожие по написанию)" if fuzzy_used else ""
        text = f"{where}найдено {total}{hint}."
    else:
        text = f"📍  {city_name} / Найдено: {total}."

    kb = _build_list_keyboard(listings, page, total)
    await render(user_id, api, msg_id, text, kb)


async def _warn_and_menu(user_id: int, api: MaxAPI, msg_id: Optional[str], warning: str) -> None:
    """Плашка с информацией + главное меню с кнопками (единый образец)."""
    from handlers import menu as menu_handler

    await menu_handler.show_warning_with_menu(user_id, api, msg_id, warning)


async def _render_similar(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int
) -> None:
    """Похожие объявления: тот же раздел и город, без текущего объявления."""
    listing = get_listing(listing_id)
    if not listing:
        await _warn_and_menu(user_id, api, msg_id, "❌ Объявление не найдено.")
        return
    channel_ids = get_listing_channel_ids(listing_id)
    if not channel_ids:
        await _warn_and_menu(
            user_id, api, msg_id, "📌 Похожих объявлений пока нет — загляни в каталог."
        )
        return
    channel_id = channel_ids[0]
    similar = [
        l for l in search_listings_in_channel(
            channel_id, listing.get("category_id"), limit=6
        )
        if l["listing_id"] != listing_id
    ][:5]
    if not similar:
        await _warn_and_menu(
            user_id, api, msg_id,
            "📌 В этом разделе пока нет других объявлений — загляни в каталог.",
        )
        return

    # Контекст каталога, чтобы «Назад к списку» из карточки вёл в список раздела
    channel = get_channel(channel_id)
    city = channel["city"] if channel else "?"
    fsm.update_data(
        user_id, city_channel_id=channel_id, category_id=listing.get("category_id")
    )
    fsm.set_state(user_id, S.BUYER_LIST)
    await render(
        user_id, api, msg_id,
        f"📌 Похожие объявления в {city}:",
        kb_similar_listings(similar, listing_id),
    )


async def _render_card_screen(user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int) -> None:
    listing = get_listing(listing_id)
    if not listing or listing["status"] != "active":
        await _warn_and_menu(user_id, api, msg_id, "❌ Объявление больше не актуально.")
        return

    photos = get_listing_photos(listing_id)
    try:
        bot_username = await api.get_username()
    except Exception:
        logger.exception("Не удалось получить username бота")
        bot_username = ""
    report_link = bot_deep_link(bot_username, f"report_{listing_id}")
    text = f"📦 {listing['title']}\n💰 {fmt_price(listing.get('price'))}\n"
    if listing.get("is_promoted"):
        # Покупатель видит, почему объявление выделено, а не просто яркое
        text += f"{promo_status_line(listing)}\n"
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}"

    kb = kb_catalog_listing(listing_id, report_link)
    attachments = photos_to_attachments(photos) + [kb]

    await render(user_id, api, msg_id, text, attachments=attachments)


async def _render_contact_screen(user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int) -> None:
    listing = get_listing(listing_id)
    if not listing or listing["status"] != "active":
        await _warn_and_menu(user_id, api, msg_id, "❌ Объявление больше не актуально.")
        return
    fsm.update_data(user_id, listing_id=listing_id, seller_id=listing["seller_id"])
    fsm.set_state(user_id, S.BUYER_MSG_TO_SELLER)
    await render(
        user_id, api, msg_id,
        f"Напиши сообщение продавцу по объявлению «{listing['title']}»:",
        kb_back(),
    )


# ==================== Обработка callback ====================

async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    state, data, fsm_msg_id = fsm.get_state(user_id)
    msg_id = fsm_msg_id

    # === Универсальный "back" ===
    if payload in ("back", "buyer_back"):
        await _handle_back(user_id, api, msg_id, state, data)
        return

    # === Возврат к подкатегориям из списка ===
    if payload == "buyer_back_sub":
        await _back_one_level(user_id, api, msg_id, data, reset_list=True)
        return

    # === ВХОД ИЗ КАНАЛА ===
    if payload == "buyer_start":
        # Экран пересоздаём (старое сообщение могло быть удалено с перепиской),
        # причём reset=True: replace_screen сам прочитает старый mid и удалит его.
        # Если очистить состояние раньше, старый экран останется и меню задвоится.
        source_chat_id = _extract_source_chat_id(callback)
        msg_id = await replace_screen(user_id, api, "Загружаю…", reset=True)
        if msg_id is None:
            logger.error("Не удалось отправить PM покупателю %s", user_id)
            return

        if source_chat_id:
            # Автовыбор города — сразу к категориям
            channel = get_channel(source_chat_id)
            if channel and channel["is_active"] and not channel["is_paused"]:
                fsm.update_data(user_id, city_channel_id=source_chat_id)
                fsm.set_state(user_id, S.BUYER_CATEGORY)
                await _render_category_screen(user_id, api, msg_id)
                return

        # Fallback: показываем выбор города
        fsm.set_state(user_id, S.BUYER_CITY)
        await _render_city_screen(user_id, api, msg_id)
        return

    # === ВЫБОР ГОРОДА ===
    if payload.startswith("buyer_city:"):
        try:
            channel_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(
            user_id,
            city_channel_id=channel_id,
            category_id=None, subcategory_id=None,
            search_words=None, exclude_words=None, page=0,
        )
        fsm.set_state(user_id, S.BUYER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)
        return

    if payload == "buyer_change_city":
        fsm.set_state(user_id, S.BUYER_CITY)
        await _render_city_screen(user_id, api, msg_id)
        return

    # === ВЫБОР КАТЕГОРИИ / ПОДКАТЕГОРИИ (любой уровень дерева) ===
    if payload.startswith(("buyer_cat:", "buyer_subcat:")):
        try:
            node_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        is_root_pick = payload.startswith("buyer_cat:")
        path = [] if is_root_pick else list(data.get("cat_path") or [])
        path.append(node_id)
        fsm.update_data(
            user_id,
            cat_path=path,
            category_id=path[0],
            subcategory_id=None,
            subtree=False,
            search_words=None, exclude_words=None, page=0,
        )
        fsm.set_state(user_id, S.BUYER_SUBCATEGORY)
        # _render_subcategory_screen сам решит: показать детей или список объявлений
        await _render_subcategory_screen(user_id, api, msg_id, node_id)
        return

    # === ВСЁ В РАЗДЕЛЕ (объявления узла и всех вложенных) ===
    if payload.startswith("buyer_all:"):
        try:
            node_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        path = list(data.get("cat_path") or [])
        if not path or path[-1] != node_id:
            path = [row["category_id"] for row in get_category_path(node_id)]
        fsm.update_data(
            user_id,
            cat_path=path,
            category_id=node_id,
            subcategory_id=node_id,
            subtree=True,
            page=0,
            search_words=None, exclude_words=None,
        )
        fsm.set_state(user_id, S.BUYER_LIST)
        await _render_list_screen(user_id, api, msg_id)
        return

    # === ПОИСК ===
    if payload == "buyer_search":
        fsm.set_state(user_id, S.BUYER_SEARCH)
        await edit(
            msg_id, api,
            "Напиши, что ищешь. Можно исключить слова: например, смартфон -чехол",
            kb_back(),
        )
        return

    # === ПАГИНАЦИЯ ===
    if payload.startswith("page:"):
        try:
            page = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(user_id, page=page)
        await _render_list_screen(user_id, api, msg_id)
        return

    # === К ПРЕДЫДУЩЕМУ СПИСКУ ===
    if payload == "back_to_list":
        # Контекст каталога мог потеряться (например, пришли из отмены жалобы):
        # тогда возвращаемся на шаг назад, а не «в никуда»
        if data.get("city_channel_id") and (data.get("subcategory_id") or data.get("category_id")):
            fsm.set_state(user_id, S.BUYER_LIST)
            await _render_list_screen(user_id, api, msg_id)
        elif data.get("city_channel_id"):
            fsm.set_state(user_id, S.BUYER_CATEGORY)
            await _render_category_screen(user_id, api, msg_id)
        else:
            await _warn_and_menu(
                user_id, api, msg_id, "Каталог закрылся — выбери раздел заново."
            )
        return

    # === КАРТОЧКА ИЗ СПИСКА ===
    if payload.startswith("buyer_card:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(user_id, current_listing_id=lid)
        try:
            await _render_card_screen(user_id, api, msg_id, lid)
        except Exception:
            # Карточка не должна «съедать» нажатие: возвращаем в меню с кнопками
            logger.exception("Не удалось показать карточку %s", lid)
            await _warn_and_menu(
                user_id, api, msg_id,
                "⚠️ Объявление не открылось. Возвращаю в главное меню — выбери раздел.",
            )
        return

    # === ПОЗВОНИТЬ ПРОДАВЦУ ===
    if payload.startswith("call:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        listing = get_listing(lid)
        numbers = phone_list((listing or {}).get("contact_info"))
        if not numbers:
            await _warn_and_menu(
                user_id, api, msg_id, "⚠️ В этом объявлении нет телефона."
            )
            return
        # MAX сам делает номер в тексте кликабельным — нажатие откроет звонок
        await notify.send_service(
            api, user_id,
            "📞 Позвони продавцу:\n" + "\n".join(numbers),
        )
        return

    # === ПОХОЖИЕ ОБЪЯВЛЕНИЯ ===
    if payload.startswith("similar:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_similar(user_id, api, msg_id, lid)
        return

    # === СВЯЗАТЬСЯ С ПРОДАВЦОМ ===
    if payload.startswith("contact:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        try:
            await _render_contact_screen(user_id, api, msg_id, lid)
        except Exception:
            logger.exception("Не удалось открыть контакты объявления %s", lid)
            await _warn_and_menu(
                user_id, api, msg_id,
                "⚠️ Контакты не открылись. Возвращаю в главное меню — выбери раздел.",
            )
        return

    # === ЖАЛОБА НА ОБЪЯВЛЕНИЕ ===
    if payload.startswith("report:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        try:
            await _render_report_reasons(user_id, api, msg_id, lid)
        except Exception:
            logger.exception("Не удалось открыть причины жалобы %s", lid)
            await _warn_and_menu(
                user_id, api, msg_id,
                "⚠️ Не получилось открыть жалобу. Возвращаю в главное меню.",
            )
        return

    if payload.startswith("reportr:"):
        parts = payload.split(":")
        if len(parts) != 3:
            return
        try:
            lid = int(parts[1])
        except ValueError:
            return
        await _register_report(user_id, api, msg_id, lid, parts[2], callback)
        return


async def _render_report_reasons(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int
) -> None:
    listing = get_listing(listing_id)
    listing = get_listing(listing_id)
    if not listing:
        await _warn_and_menu(user_id, api, msg_id, "❌ Объявление не найдено.")
        return
    await render(
        user_id, api, msg_id,
        f"🚩 На что жалуешься в объявлении «{listing['title']}»?",
        kb_report_reasons(listing_id, REPORT_REASONS),
    )


async def _register_report(
    user_id: int, api: MaxAPI, msg_id: Optional[str],
    listing_id: int, reason_code: str, callback: dict,
) -> None:
    reason = REPORT_REASONS.get(reason_code)
    if not reason:
        return
    listing = get_listing(listing_id)
    listing = get_listing(listing_id)
    if not listing:
        await _warn_and_menu(user_id, api, msg_id, "❌ Объявление не найдено.")
        return

    channel_id = _extract_source_chat_id(callback)
    created = create_report(
        listing_id, user_id, reason_code, channel_id=channel_id, comment=reason
    )
    if not created:
        await render(
            user_id, api, msg_id,
            "Ты уже жаловался на это объявление — спасибо, жалоба в работе.",
            kb_back(),
        )
        return

    log_action(user_id, audit.ACTION_REPORT_CREATED, "listing", listing_id, channel_id,
               details=reason)
    await render(
        user_id, api, msg_id,
        "🚩 Жалоба отправлена. Спасибо, что помогаешь следить за порядком.",
        kb_back(),
    )
    await _autopause_if_needed(api, listing, listing_id)


async def _autopause_if_needed(api: MaxAPI, listing: dict, listing_id: int) -> None:
    """После нескольких независимых жалоб объявление скрывается автоматически.

    Посты в каналах не удаляем: окончательное решение (вернуть или удалить)
    принимает админ, поэтому действие обратимо.
    """
    reports = count_new_reports(listing_id)
    if reports < REPORTS_TO_PAUSE:
        return

    channel_ids = get_listing_channel_ids(listing_id)
    if not pause_listing(listing_id, reason=f"Авто-пауза: жалоб — {reports}"):
        return

    label = f"«{listing['title']}»"
    log_action(None, audit.ACTION_LISTING_AUTOPAUSE, "listing", listing_id, None,
               details=f"жалоб: {reports}")
    text = (
        f"⏸ Объявление {label} автоматически скрыто из каталога: "
        f"поступило жалоб — {reports}.\n"
        "Решение (вернуть или удалить) принимает администратор."
    )

    for ch_id in channel_ids:
        await notify.notify_channel_staff(api, ch_id, text, skip_user_id=listing["seller_id"])

    if ADMIN_USER_ID:
        try:
            await notify.send_service(
                api, ADMIN_USER_ID, text,
                keyboard=inline_kb([
                    [("🚩 Открыть жалобы", "admin_reports"), ("✅  ОК", "dismiss")]
                ]),
            )
        except Exception:
            logger.exception("Не удалось уведомить админа об авто-паузе")

    try:
        await api.send_message(
            user_id=listing["seller_id"],
            text=(
                f"⚠️ Твоё объявление {label} скрыто до проверки: поступило жалоб — {reports}.\n"
                "Если это ошибка, администратор вернёт объявление в каталог."
            ),
        )
    except Exception:
        logger.exception("Не удалось уведомить продавца об авто-паузе")


async def _back_one_level(
    user_id: int, api: MaxAPI, msg_id: Optional[str], data: dict, reset_list: bool = False
) -> None:
    """Поднимается на один уровень вверх по дереву категорий."""
    path = list(data.get("cat_path") or [])
    if path:
        path.pop()

    updates: dict = {"cat_path": path, "subtree": False}
    if reset_list:
        updates.update(subcategory_id=None, page=0, search_words=None, exclude_words=None)
    fsm.update_data(user_id, **updates)

    if path:
        fsm.set_state(user_id, S.BUYER_SUBCATEGORY)
        await _render_subcategory_screen(user_id, api, msg_id, path[-1])
    else:
        fsm.set_state(user_id, S.BUYER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)


async def _handle_back(user_id: int, api: MaxAPI, msg_id: Optional[str], state: str, data: dict) -> None:
    """Универсальная навигация «назад» в зависимости от состояния."""
    if state in (S.BUYER_CATEGORY, S.BUYER_SUBCATEGORY):
        # на самом верхнем уровне «назад» ведёт к выбору города
        if data.get("cat_path"):
            await _back_one_level(user_id, api, msg_id, data)
        else:
            fsm.set_state(user_id, S.BUYER_CITY)
            await _render_city_screen(user_id, api, msg_id)

    elif state == S.BUYER_LIST:
        await _back_one_level(user_id, api, msg_id, data, reset_list=True)

    elif state == S.BUYER_SEARCH:
        fsm.set_state(user_id, S.BUYER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)

    elif state == S.BUYER_MSG_TO_SELLER:
        lid = data.get("listing_id") or data.get("current_listing_id")
        if lid:
            fsm.set_state(user_id, S.BUYER_LIST)
            await _render_list_screen(user_id, api, msg_id)
        else:
            fsm.set_state(user_id, S.BUYER_CITY)
            await _render_city_screen(user_id, api, msg_id)


# ==================== Обработка текста ====================

async def on_message(message: dict, api: MaxAPI) -> None:
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return

    state, data, msg_id = fsm.get_state(user_id)
    body = message.get("body") or {}
    text = (body.get("text") or "").strip()

    # === ПОИСК ===
    if state == S.BUYER_SEARCH:
        words, excl = parse_search_query(text)
        if not words and not excl:
            await edit(msg_id, api, "❌ Не понял запрос. Напиши ключевые слова:", kb_back())
            return
        fsm.update_data(user_id, search_words=words or None, exclude_words=excl or None, page=0)
        fsm.set_state(user_id, S.BUYER_LIST)
        await _render_list_screen(user_id, api, msg_id)
        return

    # === СООБЩЕНИЕ ПРОДАВЦУ ===
    if state == S.BUYER_MSG_TO_SELLER:
        if not text:
            return
        listing_id = data.get("listing_id")
        seller_id = data.get("seller_id")
        if not listing_id or not seller_id:
            fsm.clear(user_id)
            await _warn_and_menu(user_id, api, msg_id, "⚠️  Что-то потерялось. Начни заново.")
            return

        dialog_id = get_or_create_dialog(listing_id, user_id, seller_id)
        save_message(dialog_id, user_id, text)
        fsm.update_data(user_id, dialog_id=dialog_id)

        listing = get_listing(listing_id)
        title = listing["title"] if listing else "объявление"

        await api.send_message(
            user_id=seller_id,
            text=(
                f"💬  Сообщение по объявлению «{title}»:\n\n"
                f"{text}\n\n"
                f"Ответь мне, и я перешлю покупателю."
            ),
        )

        await edit(
            msg_id, api,
            "✅ Сообщение отправлено продавцу.\n\n"
            "Ответ придёт в этот чат.\n"
            "Ты можешь написать ещё или вернуться к списку.",
            kb_back(),
        )
        return
