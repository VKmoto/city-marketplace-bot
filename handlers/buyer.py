"""
Роль «Покупатель». Каталог (город → категория → подкатегория → список),
поиск с include/exclude, карточка объявления, ретрасляция продавцу.
"""
import logging
from typing import Optional

from config import LISTINGS_PER_PAGE
from max_api import MaxAPI
from models import (
    get_active_channels,
    get_root_categories,
    get_subcategories,
    get_channel,
    get_listing,
    get_listing_photos,
    search_listings_in_channel,
    count_search_listings,
    get_or_create_dialog,
    save_message,
)
from keyboards import (
    kb_cities_for_buyer,
    kb_categories,
    kb_categories_with_search,
    kb_catalog_listing,
    kb_back,
    inline_kb,
)
from utils import fsm
from utils.fsm import S
from utils.search_parser import parse_search_query

logger = logging.getLogger("bot.buyer")


# ==================== Утилиты ====================

def _extract_source_chat_id(callback: dict) -> int | None:
    """Достаёт chat_id канала из callback, если он там есть."""
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    raw = chat.get("chat_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None

def _extract_message_id(resp: Optional[dict]) -> Optional[int]:
    if not isinstance(resp, dict):
        return None
    msg = resp.get("message")
    raw = msg.get("message_id") if isinstance(msg, dict) else resp.get("message_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _photos_to_attachments(photo_ids: list[str]) -> list[dict]:
    return [{"type": "image", "payload": {"photo_id": p}} for p in photo_ids]


def _fmt_price(price) -> str:
    if price in (0, None):
        return "Бесплатно"
    try:
        return f"{int(price)} ₽" if float(price).is_integer() else f"{price} ₽"
    except (TypeError, ValueError):
        return str(price)


def _truncate(s: str, n: int = 35) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


async def _send_new(user_id: int, api: MaxAPI, text: str, keyboard: Optional[dict] = None) -> Optional[int]:
    att = [keyboard] if keyboard else None
    resp = await api.send_message(user_id=user_id, text=text, attachments=att)
    return _extract_message_id(resp)


async def _edit(msg_id: Optional[int], api: MaxAPI, text: str, keyboard: Optional[dict] = None) -> None:
    if msg_id is None:
        return
    att = [keyboard] if keyboard else None
    await api.update_message(msg_id, text, attachments=att)


# ==================== Экраны ====================

async def _render_city_screen(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    cities = [c for c in get_active_channels() if c["is_active"] and not c["is_paused"]]
    if not cities:
        await _edit(msg_id, api, "⚠️  Пока нет активных городов.", None)
        return
    kb = kb_cities_for_buyer(cities)
    await _edit(msg_id, api, "Каталог объявлений. Выбери город:", kb)


async def _render_category_screen(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    _, data, _ = fsm.get_state(user_id)
    channel_id = data.get("city_channel_id")
    channel = get_channel(channel_id) if channel_id else None
    city_name = channel["city"] if channel else "?"
    cats = get_root_categories()
    if not cats:
        await _edit(msg_id, api, "⚠️  Категории ещё не настроены.", kb_back())
        return
    kb = kb_categories_with_search(cats, city_id=channel_id or 0)
    await _edit(msg_id, api, f"📍  {city_name}\nВыбери категорию:", kb)


async def _render_subcategory_screen(
    user_id: int, api: MaxAPI, msg_id: Optional[int], parent_id: int
) -> None:
    _, data, _ = fsm.get_state(user_id)
    channel = get_channel(data.get("city_channel_id"))
    city_name = channel["city"] if channel else "?"
    subs = get_subcategories(parent_id)
    if not subs:
        # Если подкатегорий нет — сразу к списку объявлений в этой категории
        fsm.update_data(user_id, subcategory_id=parent_id, page=0)
        fsm.set_state(user_id, S.BUYER_LIST)
        await _render_list_screen(user_id, api, msg_id)
        return
    kb = kb_categories(subs, prefix="buyer_subcat")
    await _edit(msg_id, api, f"📍  {city_name} / Подкатегория:", kb)

def _build_list_keyboard(listings: list[dict], page: int, total: int) -> dict:
    rows: list[list[tuple[str, str]]] = []
    for l in listings:
        label = f"📦 {_truncate(l['title'])} — {_fmt_price(l.get('price'))}"
        rows.append([(label, f"buyer_card:{l['listing_id']}")])

    nav: list[tuple[str, str]] = []
    if page > 0:
        nav.append(("⬅️  Назад", f"page:{page - 1}"))
    if (page + 1) * LISTINGS_PER_PAGE < total:
        nav.append(("Вперёд ➡️ ", f"page:{page + 1}"))
    if nav:
        rows.append(nav)

    rows.append([("⬅️  К подкатегориям", "buyer_back"), ("🔍 Поиск", "buyer_search")])
    return inline_kb(rows)


async def _render_list_screen(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    _, data, _ = fsm.get_state(user_id)
    channel_id = data.get("city_channel_id")
    category_id = data.get("subcategory_id") or data.get("category_id")
    search_words = data.get("search_words")
    exclude_words = data.get("exclude_words")
    page = data.get("page", 0)

    total = count_search_listings(channel_id, category_id, search_words, exclude_words)
    listings = search_listings_in_channel(
        channel_id, category_id, search_words, exclude_words,
        limit=LISTINGS_PER_PAGE, offset=page * LISTINGS_PER_PAGE,
    )

    channel = get_channel(channel_id) if channel_id else None
    city_name = channel["city"] if channel else "?"

    if not listings:
        if search_words or exclude_words:
            text = "Результаты поиска: ничего не найдено."
        else:
            text = "Пока нет объявлений в этой подкатегории."
        await _edit(msg_id, api, text, kb_back())
        return

    if search_words or exclude_words:
        text = f"📍  {city_name} / Результаты поиска: найдено {total}."
    else:
        text = f"📍  {city_name} / Найдено: {total}."

    kb = _build_list_keyboard(listings, page, total)
    await _edit(msg_id, api, text, kb)


async def _render_card_screen(user_id: int, api: MaxAPI, msg_id: Optional[int], listing_id: int) -> None:
    listing = get_listing(listing_id)
    if not listing or listing["status"] != "active":
        await _edit(msg_id, api, "❌ Объявление больше не актуально.", kb_back())
        return

    photos = get_listing_photos(listing_id)
    text = (
        f"📦 {listing['title']}\n"
        f"💰 {_fmt_price(listing.get('price'))}\n"
    )
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}"

    kb = kb_catalog_listing(listing_id)
    attachments = _photos_to_attachments(photos) + [kb]

    if msg_id:
        await api.update_message(msg_id, text, attachments=attachments)


async def _render_contact_screen(user_id: int, api: MaxAPI, msg_id: Optional[int], listing_id: int) -> None:
    listing = get_listing(listing_id)
    if not listing or listing["status"] != "active":
        await _edit(msg_id, api, "❌ Объявление больше не актуально.", kb_back())
        return
    fsm.update_data(user_id, listing_id=listing_id, seller_id=listing["seller_id"])
    fsm.set_state(user_id, S.BUYER_MSG_TO_SELLER)
    await _edit(
        msg_id, api,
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

    # === Универсальный "back" — обрабатывает router по состоянию ===
    if payload == "back" or payload == "buyer_back":
        await _handle_back(user_id, api, fsm_msg_id, state, data)
        return

    # === ВХОД ИЗ КАНАЛА ===
    if payload == "buyer_start":
        fsm.clear(user_id)
        # Проверяем: пришёл ли callback из канала?
        source_chat_id = _extract_source_chat_id(callback)
        msg_id = await _send_new(user_id, api, "Загружаю…")
        if msg_id is None:
            logger.error("Не удалось отправить PM покупателю %s", user_id)
            return
        fsm.set_msg_id(user_id, msg_id)

        if source_chat_id:
            # Автовыбор города — сразу к категориям
            from models import get_channel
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

    # Все дальнейшие действия — редактируем то же PM
    msg_id = fsm_msg_id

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

    # === ВЫБОР КАТЕГОРИИ ===
    if payload.startswith("buyer_cat:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(
            user_id,
            category_id=cat_id, subcategory_id=None,
            search_words=None, exclude_words=None, page=0,
        )
        fsm.set_state(user_id, S.BUYER_SUBCATEGORY)
        await _render_subcategory_screen(user_id, api, msg_id, cat_id)
        return

    # === ВЫБОР ПОДКАТЕГОРИИ ===
    if payload.startswith("buyer_subcat:"):
        try:
            sub_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(user_id, subcategory_id=sub_id, page=0,
                        search_words=None, exclude_words=None)
        fsm.set_state(user_id, S.BUYER_LIST)
        await _render_list_screen(user_id, api, msg_id)
        return

    # === ПОИСК ===
    if payload == "buyer_search":
        fsm.set_state(user_id, S.BUYER_SEARCH)
        await _edit(
            msg_id, api,
            "Напиши, что ищешь. Можно исключить слова: например, `смартфон -чехол`",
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

    # === КАРТОЧКА ИЗ СПИСКА ===
    if payload.startswith("buyer_card:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(user_id, current_listing_id=lid)
        await _render_card_screen(user_id, api, msg_id, lid)
        return

    # === СВЯЗАТЬСЯ С ПРОДАВЦОМ ===
    if payload.startswith("contact:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_contact_screen(user_id, api, msg_id, lid)
        return


async def _handle_back(user_id: int, api: MaxAPI, msg_id: Optional[int], state: str, data: dict) -> None:
    """Универсальная навигация «назад» в зависимости от состояния."""
    if state == S.BUYER_CATEGORY:
        fsm.set_state(user_id, S.BUYER_CITY)
        await _render_city_screen(user_id, api, msg_id)

    elif state == S.BUYER_SUBCATEGORY:
        fsm.set_state(user_id, S.BUYER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)

    elif state == S.BUYER_LIST:
        fsm.set_state(user_id, S.BUYER_SUBCATEGORY)
        cat_id = data.get("category_id")
        if cat_id:
            await _render_subcategory_screen(user_id, api, msg_id, cat_id)
        else:
            await _render_category_screen(user_id, api, msg_id)

    elif state == S.BUYER_SEARCH:
        fsm.set_state(user_id, S.BUYER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)

    elif state == S.BUYER_MSG_TO_SELLER:
        lid = data.get("listing_id") or data.get("current_listing_id")
        if lid:
            # Возвращаемся в список, а не в карточку (карточка может быть уже неактуальна)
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
            await _edit(msg_id, api, "❌ Не понял запрос. Напиши ключевые слова:", kb_back())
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
            await _edit(msg_id, api, "⚠️  Что-то потерялось. Начни заново.", kb_back())
            fsm.clear(user_id)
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

        await _edit(
            msg_id, api,
            "✅ Сообщение отправлено продавцу.\n\n"
            "Ответ придёт в этот чат.\n"
            "Ты можешь написать ещё или вернуться к списку.",
            kb_back(),
        )
        return