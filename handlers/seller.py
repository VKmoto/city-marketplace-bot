"""
Роль «Продавец». Полный FSM-сценарий подачи объявления + управление своими объявлениями.
"""
import logging
import re
from typing import Optional

from config import (
    ADMIN_USER_ID,
    MAX_CITIES_PER_LISTING,
    MAX_PHOTOS_PER_LISTING,
    MAX_LISTINGS_PER_SELLER,
    PAYMENT_RETURN_URL,
    PROMOTION_ENABLED,
    PROMOTION_PRICES,
)
from max_api import MaxAPI
from models import (
    get_active_channels,
    get_root_categories,
    get_subcategories,
    get_category_path,
    get_channel,
    get_listing,
    get_listing_photos,
    get_seller_listings,
    can_create_listing,
    create_listing,
    is_user_blocked,
    is_muted,
    attach_listing_to_channel,
    add_listing_photo,
    mark_listing_sold,
    delete_listing,
    set_listing_message_id,
    get_channel_message_ids,
    get_listing_channel_ids,
    get_listing_post_targets,
    get_pins_for_listings,
    get_listing_pins,
    add_listing_channel,
    remove_listing_channel,
    update_listing_field,
    create_payment,
    get_pending_payment_for_listing,
    get_pending_placement_payment,
    get_payment,
    set_payment_external_id,
    set_user_profile_link,
    send_listing_to_moderation,
    log_action,
)
from keyboards import (
    kb_cities_toggle,
    kb_categories,
    kb_price,
    kb_skip_back,
    kb_photos,
    kb_contact_input,
    kb_listing_preview,
    kb_listing_manage,
    kb_listing_edit_fields,
    kb_edit_cities,
    kb_promo_durations,
    kb_back,
    inline_kb,
)
from utils import fsm
from utils import audit
from utils import notify
from utils import payments
from utils.fsm import S
from utils.validation import (
    parse_price,
    valid_contact,
    valid_description,
    valid_title,
)
from utils.common import (
    extract_message_id,
    extract_profile_link,
    extract_phone,
    fmt_price,
    listing_card_text,
    listing_post,
    photo_payload_for_storage,
    photos_to_attachments,
    promo_until_text,
    send_new,
    edit,
    render,
    replace_screen,
)

logger = logging.getLogger("bot.seller")


def _extract_source_chat_id(callback: dict) -> Optional[int]:
    """chat_id канала, если нажатие было из канала.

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


def _fmt_listing_card(listing: dict, photos_count: int = 0) -> str:
    return listing_card_text(listing, photos_count)


# ==================== Экраны продавца ====================

def _paused_channels_notice() -> Optional[str]:
    """Объяснение, если подавать некуда: все каналы на паузе или нет ни одного.

    Раньше в этом случае показывался экран выбора города **без городов**: список
    исчезал молча, «Далее» ничего не делал.
    """
    channels = get_active_channels()
    active = [c for c in channels if c["is_active"] and not c["is_paused"]]
    if active:
        return None
    paused = [c for c in channels if c["is_active"] and c["is_paused"]]
    if not paused:
        return (
            "❌ Подача объявлений пока недоступна: администратор ещё не подключил "
            "ни одного канала."
        )
    lines = ["⏸ Подача объявлений временно приостановлена — канал на паузе:"]
    for ch in paused[:5]:
        reason = (ch.get("pause_reason") or "").strip()
        tail = f" Причина: {reason}" if reason else ""
        lines.append(f"• «{ch['title']}» ({ch['city']}).{tail}")
    lines.append("")
    lines.append("Когда приём возобновится, кнопка «📝 Подать объявление» снова заработает.")
    return "\n".join(lines)


async def _render_city_screen(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    _, data, _ = fsm.get_state(user_id)
    notice = _paused_channels_notice()
    if notice:
        # Список городов пуст — говорим об этом словами, а не пустым экраном
        fsm.clear(user_id)
        await edit(msg_id, api, notice, inline_kb([[("🏠 В меню", "start_menu")]]))
        return
    cities = [c for c in get_active_channels() if c["is_active"] and not c["is_paused"]]
    selected = data.get("selected_cities", [])
    text = (
        "Привет! Я помогу подать объявление.\n"
        f"Выбери город (можно несколько, максимум {MAX_CITIES_PER_LISTING}):"
    )
    kb = kb_cities_toggle(cities, selected)
    await edit(msg_id, api, text, kb)


async def _render_category_screen(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    await _render_category_level(user_id, api, msg_id, [])


async def _render_category_level(
    user_id: int, api: MaxAPI, msg_id: Optional[str], path: list
) -> None:
    """Показывает элементы текущего уровня дерева категорий.

    `path` — цепочка выбранных узлов от корня. Показываем детей последнего узла;
    если детей нет, узел считается листом и выбирается как категория объявления.
    Так работает дерево любой глубины (ограничение — MAX_CATEGORY_LEVELS в админке).
    """
    node_id = path[-1] if path else None
    children = get_subcategories(node_id) if node_id else get_root_categories()

    if not children:
        if node_id is None:
            await edit(msg_id, api, "⚠️  Категории ещё не настроены администратором.", kb_back())
            return
        fsm.update_data(
            user_id,
            cat_path=path,
            category_id=path[0],
            subcategory_id=node_id,
        )
        fsm.set_state(user_id, S.SELLER_TITLE)
        await edit(msg_id, api, "Напиши название объявления (3–100 символов):", kb_back())
        return

    fsm.update_data(user_id, cat_path=path, category_id=path[0] if path else None)
    fsm.set_state(user_id, S.SELLER_CATEGORY)
    if node_id:
        crumbs = " → ".join(node["name"] for node in get_category_path(node_id))
        text = f"{crumbs}\n\nЧто именно? Выбери подкатегорию:"
    else:
        text = "Выбери категорию:"
    await edit(msg_id, api, text, kb_categories(children, prefix="seller_cat"))


async def _render_subcategory_screen(
    user_id: int, api: MaxAPI, msg_id: Optional[str], parent_id: int
) -> None:
    """Совместимость со старыми сообщениями: показываем детей выбранного узла."""
    _, data, _ = fsm.get_state(user_id)
    path = list(data.get("cat_path") or [])
    if not path or path[-1] != parent_id:
        path = [node["category_id"] for node in get_category_path(parent_id)]
    await _render_category_level(user_id, api, msg_id, path)


# ==================== Обработка callback ====================

async def on_callback(callback: dict, api: MaxAPI) -> None:
    """Обработка callback-кнопок продавца."""
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    state, data, fsm_msg_id = fsm.get_state(user_id)

    # ID сообщения, к которому привязана кнопка (для редактирования)
    cb_message = callback.get("message") or {}
    cb_msg_id = extract_message_id({"message": cb_message})

    # ---------- ВХОД ИЗ КАНАЛА ----------
    if payload == "seller_start":
        if is_user_blocked(user_id):
            await notify.send_warning(
                api, user_id,
                "🚫 Подача объявлений заблокирована администратором.\n"
                "Если считаешь это ошибкой — напиши администратору.",
            )
            return
        if not can_create_listing(user_id):
            await notify.send_warning(
                api, user_id,
                f"❌ Достигнут лимит: {MAX_LISTINGS_PER_SELLER} активных объявлений.\n"
                f"Удали одно из существующих через «📋 Мои объявления».",
            )
            return
        # Нечего выбирать: все каналы на паузе. Говорим это плашкой, не трогая меню,
        # иначе экран выбора города оказывался пустым и «исчезал»
        notice = _paused_channels_notice()
        if notice:
            await notify.send_warning(api, user_id, notice)
            return

        # Запоминаем старый экран и сбрасываем сценарий: новый черновик, новый экран
        old_msg_id = fsm.get_state(user_id)[2]
        fsm.clear(user_id)

        # Определяем исходный канал из callback
        source_chat_id = _extract_source_chat_id(callback)
        initial_cities: list = []
        if source_chat_id:
            ch = get_channel(source_chat_id)
            if ch and ch["is_active"] and not ch["is_paused"]:
                initial_cities = [source_chat_id]

        fsm.set_state(user_id, S.SELLER_CITY, selected_cities=initial_cities)
        # Экран пересоздаём: старый удаляем, новый присылаем отдельным сообщением
        msg_id = await replace_screen(user_id, api, "Загружаю…", old_msg_id=old_msg_id)
        if msg_id is None:
            logger.error("Не удалось получить message_id PM для user=%s", user_id)
            fsm.clear(user_id)
            return
        await _render_city_screen(user_id, api, msg_id)
        return

    # Для всех дальнейших экранов — редактируем то же сообщение
    msg_id = fsm_msg_id or cb_msg_id

    # ---------- ЭКРАН ГОРОДОВ ----------
    if payload.startswith("sel_city:"):
        try:
            channel_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        selected = list(data.get("selected_cities", []))
        if channel_id in selected:
            selected.remove(channel_id)
        else:
            if len(selected) >= MAX_CITIES_PER_LISTING:
                await edit(
                    msg_id, api,
                    f"⚠️  Можно выбрать не более {MAX_CITIES_PER_LISTING} городов.",
                    kb_cities_toggle(get_active_channels(), selected),
                )
                return
            selected.append(channel_id)
        fsm.update_data(user_id, selected_cities=selected)
        await _render_city_screen(user_id, api, msg_id)
        return

    if payload == "cities_done":
        # Каналы могли поставить на паузу, пока человек был на экране городов
        notice = _paused_channels_notice()
        if notice:
            fsm.clear(user_id)
            await edit(msg_id, api, notice, inline_kb([[("🏠 В меню", "start_menu")]]))
            return
        if not data.get("selected_cities"):
            return
        fsm.set_state(user_id, S.SELLER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)
        return

    if payload == "cancel":
        fsm.clear(user_id)
        from handlers import menu as menu_handler

        await menu_handler.show_warning_with_menu(
            user_id, api, msg_id, "❌ Подача объявления отменена."
        )
        return

    # ---------- ЭКРАН КАТЕГОРИИ (любой уровень дерева) ----------
    if payload.startswith(("seller_cat:", "seller_subcat:")):
        try:
            node_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        path = list(data.get("cat_path") or [])
        path.append(node_id)
        await _render_category_level(user_id, api, msg_id, path)
        return

    # ---------- ВОЗВРАТ НАЗАД ----------
    if payload == "back":
        if state in (S.SELLER_CATEGORY, S.SELLER_SUBCATEGORY, S.SELLER_TITLE):
            path = list(data.get("cat_path") or [])
            if path:
                path.pop()
            if not path:
                # выше категорий только выбор города — это и есть предыдущий шаг
                fsm.set_state(user_id, S.SELLER_CITY)
                await _render_city_screen(user_id, api, msg_id)
                return
            await _render_category_level(user_id, api, msg_id, path)
        elif state == S.SELLER_PRICE:
            fsm.set_state(user_id, S.SELLER_TITLE)
            await edit(msg_id, api, "Напиши название объявления (3–100 символов):", kb_back())
        elif state == S.SELLER_DESCRIPTION:
            fsm.set_state(user_id, S.SELLER_PRICE)
            await edit(
                msg_id, api,
                "Укажи цену (только число, в рублях) или выбери «Бесплатно»:",
                kb_price(),
            )
        elif state == S.SELLER_CONTACT:
            fsm.set_state(user_id, S.SELLER_DESCRIPTION)
            await edit(
                msg_id, api, "Добавь описание (или пропусти):",
                kb_skip_back(),
            )
        elif state == S.SELLER_PHOTOS:
            fsm.set_state(user_id, S.SELLER_CONTACT)
            await edit(msg_id, api, CONTACT_PROMPT, kb_contact_input())
        return

    # ---------- ЭКРАН ЦЕНЫ ----------
    if payload == "price_free":
        fsm.update_data(user_id, price=0)
        fsm.set_state(user_id, S.SELLER_DESCRIPTION)
        await edit(msg_id, api, "Добавь описание (или пропусти):", kb_skip_back())
        return

    # ---------- ПРОПУСК ----------
    if payload == "skip":
        if state == S.SELLER_DESCRIPTION:
            fsm.update_data(user_id, description=None)
            fsm.set_state(user_id, S.SELLER_CONTACT)
            await edit(msg_id, api, CONTACT_PROMPT, kb_contact_input())
        return

    # ---------- ЭКРАН ФОТО ----------
    if payload == "photos_skip":
        fsm.update_data(user_id, photos=[])
        fsm.set_state(user_id, S.SELLER_PREVIEW)
        await _render_preview(user_id, api, msg_id)
        return

    if payload == "photos_done":
        fsm.set_state(user_id, S.SELLER_PREVIEW)
        await _render_preview(user_id, api, msg_id)
        return

    # ---------- ПУБЛИКАЦИЯ ----------
    if payload == "listing_publish":
        await _publish_listing(user_id, api, msg_id)
        return

    if payload == "listing_cancel":
        fsm.clear(user_id)
        from handlers import menu as menu_handler

        await menu_handler.show_warning_with_menu(
            user_id, api, msg_id, "❌ Подача объявления отменена."
        )
        return

    if payload == "listing_edit":
        fsm.set_state(user_id, S.SELLER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)
        return

    # ---------- УПРАВЛЕНИЕ СВОИМИ ОБЪЯВЛЕНИЯМИ ----------
    if payload == "my_listings":
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return

    if payload.startswith("myedit:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_listing_manage(user_id, api, msg_id, lid)
        return

    # ---------- ПРАВКА ПОДАННОГО ОБЪЯВЛЕНИЯ ----------
    if payload.startswith("editf_cities:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        if not _own_listing(user_id, lid):
            await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
            return
        fsm.update_data(user_id, edit_listing_id=lid, edit_cities=None)
        await _render_edit_cities(user_id, api, msg_id, lid)
        return

    if payload.startswith("editcity_toggle:"):
        try:
            cid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        lid = fsm.get_state(user_id)[1].get("edit_listing_id")
        if not lid:
            return
        selected = _edit_cities_selection(user_id, lid)
        if cid in selected:
            if len(selected) == 1:
                await notify.send_warning(api, user_id, "⚠️  Оставьте хотя бы один город.")
                return
            selected.remove(cid)
        else:
            if len(selected) >= MAX_CITIES_PER_LISTING:
                await notify.send_warning(
                    api, user_id,
                    f"⚠️  Городов может быть не больше {MAX_CITIES_PER_LISTING}.",
                )
                return
            selected.append(cid)
        fsm.update_data(user_id, edit_cities=sorted(selected))
        await _render_edit_cities(user_id, api, msg_id, lid)
        return

    if payload.startswith("editcity_done:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _apply_edit_cities(user_id, api, msg_id, lid)
        return

    if payload.startswith("editf_menu:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_edit_fields(user_id, api, msg_id, lid)
        return

    if payload.startswith("editf:"):
        parts = payload.split(":")
        if len(parts) != 3:
            return
        field = parts[1]
        try:
            lid = int(parts[2])
        except ValueError:
            return
        await _start_field_edit(user_id, api, msg_id, lid, field)
        return

    # ---------- ПРОДВИЖЕНИЕ ОБЪЯВЛЕНИЯ ----------
    if payload.startswith("promo_menu:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_promo_durations(
            user_id, api, msg_id, lid, callback_id=callback.get("callback_id")
        )
        return

    if payload.startswith("promo:"):
        parts = payload.split(":")
        if len(parts) != 3:
            return
        try:
            lid, days = int(parts[1]), int(parts[2])
        except ValueError:
            return
        await _request_promotion(user_id, api, msg_id, lid, days)
        return

    if payload.startswith("pay:"):
        try:
            payment_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _start_payment(
            user_id, api, msg_id, payment_id, callback_id=callback.get("callback_id")
        )
        return

    if payload.startswith("mydel:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        listing = get_listing(lid)
        if listing and listing["seller_id"] == user_id:
            await _release_listing_pins(api, lid)
            await _hide_channel_posts(api, lid)
            delete_listing(lid)
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return

    if payload.startswith("mysold:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        listing = get_listing(lid)
        if listing and listing["seller_id"] == user_id:
            await _release_listing_pins(api, lid)
            await _hide_channel_posts(api, lid)
            mark_listing_sold(lid)
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return


async def _render_promo_durations(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int,
    callback_id: Optional[str] = None,
) -> None:
    """Продавец выбирает, на сколько дней поднять объявление.

    Короткие отказы («продвижение не подключено», «объявление не найдено») — тостами:
    это ответ на нажатие, читать их повторно незачем, а экран остаётся прежним.
    Более содержательные («уже есть заявка», «нельзя поднять проданное») — плашками:
    там цифры и правила, их нужно прочитать.
    """
    if not PROMOTION_ENABLED:
        await notify.send_toast(
            api, callback_id, "⬆️ Платное продвижение пока не подключено", user_id
        )
        return
    listing = _own_listing(user_id, listing_id)
    if not listing:
        await notify.send_toast(api, callback_id, "Объявление не найдено", user_id)
        return
    if listing["status"] not in ("active", "pending"):
        await notify.send_warning(
            api, user_id,
            "Поднять можно только актуальное объявление — не проданное и не удалённое.",
        )
        return
    pending = get_pending_payment_for_listing(listing_id)
    if pending:
        await notify.send_warning(
            api, user_id,
            f"Заявка на продвижение уже создана: {pending['days']} дн. за "
            f"{pending['amount']} ₽. Ждёт подтверждения оплаты администратором.",
        )
        return
    await render(
        user_id, api, msg_id,
        "🔥 Выделить объявление в канале\n\n"
        "Платное объявление выходит с акцентом: красный ярлык «🔥 ПОДНЯТО» с датой, "
        "крупный заголовок и отметка в каталоге — его видно в ленте, даже когда пост "
        "уже не первый.\n\n"
        "На сколько дней?",
        kb_promo_durations(listing_id, PROMOTION_PRICES),
    )


async def _request_promotion(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int, days: int
) -> None:
    """Создаёт заявку на продвижение: оплату подтверждает админ (пока нет провайдера).

    Отказы (выключено, объявление не найдено, заявка уже есть) — эфемерные плашки:
    экран не меняем, чтобы человек не терял навигацию.
    """
    if not PROMOTION_ENABLED:
        await notify.send_warning(api, user_id, "⬆️ Платное продвижение пока не подключено.")
        return
    price = PROMOTION_PRICES.get(days)
    if price is None:
        return
    listing = _own_listing(user_id, listing_id)
    if not listing:
        await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
        return
    if get_pending_payment_for_listing(listing_id):
        await notify.send_warning(
            api, user_id, "Заявка уже создана и ждёт подтверждения оплаты.",
        )
        return

    payment_id = create_payment(listing_id, user_id, price, days)
    log_action(
        user_id, audit.ACTION_PROMO_REQUEST, "listing", listing_id,
        details=f"{days} дн. за {price} ₽ (заявка #{payment_id})",
    )

    if ADMIN_USER_ID:
        try:
            await notify.send_service(
                api, ADMIN_USER_ID,
                (
                    "💰 Новая заявка на продвижение\n\n"
                    f"📦 {listing['title']}\n"
                    f"⬆️ {days} дн. · {price} ₽\n"
                    f"👤 Продавец: {user_id}\n"
                    f"🆔 Заявка #{payment_id}"
                ),
                keyboard=inline_kb([
                    [("💰 Открыть платежи", "admin_payments"), ("✅  ОК", "dismiss")]
                ]),
            )
        except Exception:
            logger.exception("Не удалось уведомить админа о заявке на продвижение")

    await _render_payment_screen(
        user_id, api, msg_id,
        {"payment_id": payment_id, "days": days, "amount": price},
        listing,
    )


async def _render_payment_screen(
    user_id: int, api: MaxAPI, msg_id: Optional[str], payment: dict, listing: dict
) -> None:
    """Место оплаты в боте: описание заказа и кнопка «Оплатить»."""
    text = (
        "💳 Оплата продвижения\n\n"
        f"📦 {listing.get('title') or 'объявление'}\n"
        f"⬆️ Срок: {payment.get('days')} дн.\n"
        f"💵 К оплате: {payment.get('amount')} ₽\n\n"
        "Нажми «Оплатить» — откроется защищённая платёжная форма. "
        "Продвижение включится автоматически после подтверждения оплаты."
    )
    await render(
        user_id, api, msg_id, text,
        inline_kb([
            [("💳 Оплатить", f"pay:{payment.get('payment_id')}")],
            [("⬅️  К объявлению", f"myedit:{listing.get('listing_id')}")],
        ]),
    )


async def _start_payment(
    user_id: int, api: MaxAPI, msg_id: Optional[str], payment_id: int,
    callback_id: Optional[str] = None,
) -> None:
    """Создаёт платёж у провайдера (если реквизиты заданы) и показывает ссылку на оплату.

    «Заявка уже обработана» — тост: это ответ на нажатие, читать его повторно незачем.
    «Заявка не найдена» остаётся плашкой: там возможен разбор (чужой платёж, опечатка),
    и текст лучше не терять.
    """
    payment = get_payment(payment_id)
    if not payment or payment.get("user_id") != user_id:
        await notify.send_warning(api, user_id, "⚠️  Заявка не найдена.")
        return
    if payment.get("status") != "pending":
        await notify.send_toast(api, callback_id, "Эта заявка уже обработана", user_id)
        return

    url = None
    is_placement = (payment.get("kind") or "promotion") == "placement"
    if is_placement:
        channel_id = payment.get("channel_id")
        channel = (get_channel(channel_id) or {}) if channel_id else {}
        description = (
            f"Размещение объявления #{payment.get('listing_id')} "
            f"в канале «{channel.get('title') or channel_id or '—'}»"
        )
    else:
        description = (
            f"Продвижение объявления #{payment.get('listing_id')} "
            f"на {payment.get('days')} дн."
        )
    if payments.yookassa_enabled():
        created = await payments.create_yookassa_payment(
            payment,
            return_url=PAYMENT_RETURN_URL,
            description=description,
        )
        if created:
            if created.get("id"):
                set_payment_external_id(payment_id, created["id"])
            url = (created.get("confirmation") or {}).get("confirmation_url")

    if url:
        await render(
            user_id, api, msg_id,
            f"💳 Оплата {payment.get('amount')} ₽\n\n"
            f"Ссылка на оплату:\n{url}\n\n"
            "После оплаты всё включится автоматически — вернись в этот чат.",
            kb_back(),
        )
        return

    what_happens = (
        "объявление выйдет в канал" if is_placement else "продвижение включится"
    )
    await notify.send_warning(
        api, user_id,
        "💳 Онлайн-оплата ещё подключается.\n"
        f"Заявка передана администратору: он подтвердит поступление, и {what_happens}.",
    )


# Ограничение колонки contact_info VARCHAR(255): проверяем до вставки в БД,
# иначе psycopg2 падает с DataError и продавец не понимает, что произошло.
MAX_CONTACT_LENGTH = 255
CONTACT_PROMPT = (
    "Напиши контакт для связи — телефон, почту или ссылку.\n"
    "Можно указать контакт другого человека — например, если размещаешь чужое объявление.\n"
    "Можно несколько контактов сразу, по одному в строке.\n\n"
    "Или нажми «📱 Поделиться контактом» — подставится твой номер из MAX."
)
# TEL;TYPE=cell:+79990000000 в vcf_info от кнопки «Поделиться контактом»
_TEL_RE = re.compile(r"TEL[^:]*:\s*([+\d][\d\-\s()]{2,})", re.IGNORECASE)


def _extract_shared_contact(message: dict) -> Optional[str]:
    """Достаёт телефон из вложения-контакта (кнопка «Поделиться контактом»).

    В VCF номер приходит без «+» (`TEL;TYPE=cell:79990000000`), поэтому приводим его
    к привычному виду +7XXXXXXXXXX — иначе в объявлении теряется плюс.
    """
    body = message.get("body") or {}
    for att in body.get("attachments") or []:
        if not isinstance(att, dict) or att.get("type") != "contact":
            continue
        payload = att.get("payload") or {}
        match = _TEL_RE.search(str(payload.get("vcf_info") or ""))
        if not match:
            continue
        raw = match.group(1).strip()
        tel = extract_phone(raw)
        return tel.replace("tel:", "") if tel else raw
    return None

EDIT_PROMPTS = {
    S.SELLER_EDIT_TITLE: ("title", "Напиши новое название объявления (3–100 символов):"),
    S.SELLER_EDIT_PRICE: ("price", "Напиши новую цену числом (или «бесплатно»):"),
    S.SELLER_EDIT_DESCRIPTION: ("description", "Напиши новое описание объявления:"),
    S.SELLER_EDIT_CONTACT: ("contact_info", "Напиши новый контакт для связи:"),
}

FIELD_TO_STATE = {
    "title": S.SELLER_EDIT_TITLE,
    "price": S.SELLER_EDIT_PRICE,
    "description": S.SELLER_EDIT_DESCRIPTION,
    "contact_info": S.SELLER_EDIT_CONTACT,
}


def _own_listing(user_id: int, listing_id) -> Optional[dict]:
    """Объявление пользователя или None (чужое/несуществующее править нельзя)."""
    if not listing_id:
        return None
    listing = get_listing(listing_id)
    if not listing or listing["seller_id"] != user_id:
        return None
    return listing


async def _render_edit_fields(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int
) -> None:
    listing = _own_listing(user_id, listing_id)
    if not listing:
        await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
        return
    photos = get_listing_photos(listing_id)
    text = _fmt_listing_card(listing, photos_count=len(photos))
    text += "\n\nЧто изменить?"
    attachments = photos_to_attachments(photos) + [kb_listing_edit_fields(listing_id)]
    await render(user_id, api, msg_id, text, attachments=attachments)


async def _render_edit_cities(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int
) -> None:
    """Экран «Города» при правке: отметить/снять и сохранить."""
    listing = _own_listing(user_id, listing_id)
    if not listing:
        await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
        return
    channels = [ch for ch in get_active_channels() if ch["is_active"]]
    selected = _edit_cities_selection(user_id, listing_id)
    text = (
        "🌍 Где показываем\n\n"
        "Отметь города кнопками ниже и нажми «Сохранить».\n"
        "Новый город проверит модератор этого канала: объявление вернётся "
        "в очередь проверки, а прежние посты бот снимает."
    )
    await render(
        user_id, api, msg_id, text, kb_edit_cities(channels, selected, listing_id)
    )


def _edit_cities_selection(user_id: int, listing_id: int) -> list[int]:
    """Выбор городов на экране правки: что отметил продавец или что уже опубликовано."""
    stored = fsm.get_state(user_id)[1].get("edit_cities")
    if isinstance(stored, list) and stored:
        return [int(cid) for cid in stored]
    return [int(cid) for cid in get_listing_channel_ids(listing_id)]


async def _apply_edit_cities(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int
) -> None:
    """Применяет новый набор городов: добавляет, снимает и отправляет на проверку."""
    from utils.billing import release_channel_pin
    from utils.city_change import CityChangeError, plan_city_change

    listing = _own_listing(user_id, listing_id)
    if not listing:
        await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
        return
    wanted = _edit_cities_selection(user_id, listing_id)
    current = [int(cid) for cid in get_listing_channel_ids(listing_id)]
    pins = get_pins_for_listings([listing_id]).get(listing_id) or {}
    try:
        plan = plan_city_change(
            wanted, current, get_active_channels(),
            pinned_channel=pins.get("channel_id"), limit=MAX_CITIES_PER_LISTING,
        )
    except CityChangeError as error:
        await notify.send_warning(api, user_id, f"❌ {error.message}")
        await _render_edit_cities(user_id, api, msg_id, listing_id)
        return
    if not plan["added"] and not plan["removed"]:
        fsm.update_data(user_id, edit_cities=None)
        await _render_edit_fields(user_id, api, msg_id, listing_id)
        return

    try:
        await apply_city_changes(api, listing_id, plan, listing.get("title") or "")
    except Exception:
        logger.exception("Не удалось применить смену городов для %s", listing_id)
        await notify.send_warning(api, user_id, "⚠️  Не получилось сохранить города.")
        return

    fsm.update_data(user_id, edit_cities=None)
    log_action(user_id, audit.ACTION_LISTING_EDIT, "listing", listing_id,
               details="города")
    parts = ["✅ Города обновлены"]
    if plan["added"]:
        parts.append(f"новые города ушли на проверку: {len(plan['added'])}")
    if plan["removed"]:
        parts.append(f"снято: {len(plan['removed'])}")
    await notify.send_warning(api, user_id, ", ".join(parts) + ".")
    await _render_listing_manage(user_id, api, msg_id, listing_id)


async def _start_field_edit(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int, field: str
) -> None:
    state = FIELD_TO_STATE.get(field)
    if not state:
        return
    if not _own_listing(user_id, listing_id):
        await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
        return
    fsm.set_state(user_id, state)
    fsm.update_data(user_id, edit_listing_id=listing_id)
    # Для контакта доступна опция «Поделиться контактом», для остальных полей — «Назад»
    keyboard = kb_contact_input() if field == "contact_info" else kb_back()
    await render(user_id, api, msg_id, EDIT_PROMPTS[state][1], keyboard)


def _validate_edit(field: str, text: str):
    """Проверяет новое значение. Возвращает (значение, текст ошибки, примечание)."""
    if field == "title":
        return (*valid_title(text), None)
    if field == "price":
        price, error = parse_price(text)
        if error:
            return None, error, None
        return price, None, None
    if field == "description":
        value, note = valid_description(text)
        return value, None, note
    if field == "contact_info":
        value, error = valid_contact(text)
        return value, error, None
    return None, "Это поле нельзя изменить.", None


async def _sync_channel_posts(api: MaxAPI, listing_id: int) -> int:
    """Обновляет посты объявления в каналах после правки.

    Бот может редактировать только свои сообщения и должен быть админом канала,
    поэтому ошибки не считаем фатальными. Вложения не передаём — MAX оставляет
    прежние кнопки (contact/report), меняется только текст.
    """
    listing = get_listing(listing_id)
    if not listing:
        return 0
    post_text, post_format = listing_post(listing)
    updated = 0
    for target in get_listing_post_targets(listing_id):
        try:
            if await api.update_message(
                target["message_id"], post_text, format=post_format
            ):
                updated += 1
            else:
                logger.warning(
                    "Не удалось обновить пост %s объявления %s", target["message_id"], listing_id
                )
        except Exception:
            logger.exception("Ошибка обновления поста объявления %s", listing_id)
    return updated


async def _notify_moderators_about_edit(api: MaxAPI, listing_id: int, title: str) -> None:
    """Сообщает модераторам каналов и админу, что продавец изменил объявление."""
    for ch_id in get_listing_channel_ids(listing_id):
        text = (
            f"✏️ Продавец изменил объявление «{title}» в канале "
            f"«{notify.channel_label(ch_id)}».\n"
            "Проверь, что оно по-прежнему соответствует правилам."
        )
        try:
            await notify.notify_channel_staff(api, ch_id, text)
        except Exception:
            logger.exception("Не удалось уведомить модераторов канала %s", ch_id)
        if ADMIN_USER_ID:
            try:
                if not is_muted(ADMIN_USER_ID, ch_id):
                    await notify.send_warning(api, ADMIN_USER_ID, text)
            except Exception:
                logger.exception("Не удалось уведомить админа об изменении объявления")


async def on_edit_message(message: dict, api: MaxAPI) -> None:
    """Правка поданного объявления: пришёл новый текст поля."""
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return

    state, data, msg_id = fsm.get_state(user_id)
    prompt = EDIT_PROMPTS.get(state)
    if not prompt:
        return
    field, hint = prompt

    body = message.get("body") or {}
    text = (body.get("text") or "").strip()
    if field == "contact_info":
        # Правка контакта тоже принимает «Поделиться контактом»
        text = _extract_shared_contact(message) or text

    listing_id = data.get("edit_listing_id")
    listing = _own_listing(user_id, listing_id)
    if not listing:
        fsm.set_state(user_id, S.IDLE)
        await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
        return

    no_edit, note, edit_note = _validate_edit(field, text)
    value, error, note = _validate_edit(field, text)
    if error:
        await edit(msg_id, api, f"❌ {error}\n\n{hint}", kb_back())
        return

    update_listing_field(listing_id, field, value)
    fsm.set_state(user_id, S.IDLE)
    log_action(
        user_id, audit.ACTION_LISTING_EDIT, "listing", listing_id,
        details=f"{field}: {value}"[:180],
    )

    # Правка опубликованного объявления уходит на повторную модерацию: пост скрываем,
    # статус сбрасываем — модератор увидит новый текст и решит заново
    was_published = bool(get_listing_post_targets(listing_id))
    await _hide_channel_posts(api, listing_id)
    if was_published:
        send_listing_to_moderation(listing_id)
    await _notify_moderators_about_edit(api, listing_id, listing.get("title") or "")

    if was_published:
        note = (
            "✏️ Изменения сохранены и отправлены на повторную проверку.\n"
            "Пост в канале снова появится после одобрения модератором."
        )
    else:
        note = "✅ Изменения сохранены."
    if edit_note:
        note = f"{edit_note}\n\n{note}"
    await _render_listing_manage(user_id, api, msg_id, listing_id, note=note)


async def apply_city_changes(
    api: Optional[MaxAPI], listing_id: int, plan: dict, title: str = ""
) -> None:
    """Применяет смену городов, **не трогая уже одобренные посты**.

    Правка одного только набора городов не должна снимать объявление с других
    городов: добавленный город уходит на проверку (пост появится после одобрения),
    снятый теряет только свой пост. Иначе выделенное объявление пропадало из всех
    каналов на время повторной модерации — а за это время оплаченное выделение
    просто сгорало.
    """
    from utils.billing import release_channel_pin

    targets: dict[int, str] = {}
    if api is not None:
        try:
            targets = {
                int(target["channel_id"]): str(target.get("message_id") or "")
                for target in get_listing_post_targets(listing_id)
            }
        except Exception:
            logger.exception("Не удалось прочитать посты объявления %s", listing_id)

    for channel_id in plan.get("pinned_removed", []):
        if api is None:
            break
        try:
            await release_channel_pin(api, int(channel_id))
        except Exception:
            logger.exception("Не удалось вернуть шапку канала %s", channel_id)

    for channel_id in plan["removed"]:
        mid = targets.get(int(channel_id))
        if api is not None and mid:
            try:
                await api.delete_message(mid)
            except Exception:
                logger.warning("Не удалось снять пост %s в канале %s", mid, channel_id)
        remove_listing_channel(listing_id, channel_id)

    for channel_id in plan["added"]:
        add_listing_channel(listing_id, channel_id)

    if api is None:
        return
    for channel_id in plan["added"]:
        text = (
            f"✏️ Продавец добавил объявление «{title or 'объявление'}» в твой город.\n"
            "Проверь его, как новое: пост выйдет после одобрения."
        )
        try:
            await notify.notify_channel_staff(api, channel_id, text)
        except Exception:
            logger.exception("Не удалось уведомить модераторов канала %s", channel_id)


async def _release_listing_pins(api: MaxAPI, listing_id: int) -> None:
    """Возвращает шапки каналов, где объявление было платно закреплено.

    Объявление снимают или удаляют — место в шапке освобождаем сразу: держать его
    оплаченным мёртвым объявлением нельзя, а человек вправе убрать своё.
    """
    from utils.billing import release_channel_pin

    for pin in get_listing_pins(listing_id):
        try:
            await release_channel_pin(
                api, int(pin["channel_id"]), header_mid=str(pin.get("header_mid") or "")
            )
        except Exception:
            logger.exception(
                "Не удалось вернуть шапку канала %s", pin.get("channel_id")
            )


async def _hide_channel_posts(api: MaxAPI, listing_id: int) -> None:
    """Best-effort удаление постов объявления из каналов (по сохранённым message_id)."""
    for mid in get_channel_message_ids(listing_id):
        try:
            await api.delete_message(mid)
        except Exception:
            logger.warning("Не удалось удалить пост %s объявления %s", mid, listing_id)


# ==================== Обработка текстов и фото ====================

async def on_message(message: dict, api: MaxAPI) -> None:
    """Обрабатывает тексты и фото внутри FSM продавца."""
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return

    state, data, msg_id = fsm.get_state(user_id)
    body = message.get("body") or {}
    text = (body.get("text") or "").strip()
    attachments = body.get("attachments") or []

    # ---------- НАЗВАНИЕ ----------
    if state == S.SELLER_TITLE:
        title, error = valid_title(text)
        if error:
            await edit(
                msg_id, api,
                f"❌ {error}\nТы ввёл {len(text)} символов. Попробуй снова:",
                kb_back(),
            )
            return
        fsm.update_data(user_id, title=title)
        fsm.set_state(user_id, S.SELLER_PRICE)
        await edit(
            msg_id, api,
            "Укажи цену (только число, в рублях) или выбери «Бесплатно»:",
            kb_price(),
        )
        return

    # ---------- ЦЕНА ----------
    if state == S.SELLER_PRICE:
        price, error = parse_price(text)
        if error or price is None:
            await edit(
                msg_id, api,
                f"❌ {error or 'Не похоже на число.'}\n"
                "Введи цену цифрами (например, 1500) или нажми «Бесплатно»:",
                kb_price(),
            )
            return
        fsm.update_data(user_id, price=price)
        fsm.set_state(user_id, S.SELLER_DESCRIPTION)
        await edit(msg_id, api, "Добавь описание (или пропусти):", kb_skip_back())
        return

    # ---------- ОПИСАНИЕ ----------
    if state == S.SELLER_DESCRIPTION:
        description, note = valid_description(text)
        fsm.update_data(user_id, description=description)
        fsm.set_state(user_id, S.SELLER_CONTACT)
        text_out = CONTACT_PROMPT if not note else f"{note}\n\n{CONTACT_PROMPT}"
        await edit(msg_id, api, text_out, kb_contact_input())
        return

    # ---------- КОНТАКТ ----------
    if state == S.SELLER_CONTACT:
        shared = _extract_shared_contact(message)
        if shared:
            # «Поделиться контактом» — опция: подставляем номер из MAX как текст
            text = shared
        if len(text) < 3:
            await edit(
                msg_id, api,
                "❌ Контакт слишком короткий. Напиши ещё раз (минимум 3 символа):",
                kb_back(),
            )
            return
        if len(text) > MAX_CONTACT_LENGTH:
            # Раньше длинный контакт падал в БД (DataError) и продавец не получал ответа.
            await edit(
                msg_id, api,
                f"❌ Контакт слишком длинный: максимум {MAX_CONTACT_LENGTH} символов. "
                "Напиши короче:",
                kb_back(),
            )
            return
        fsm.update_data(user_id, contact_info=text, contact_shared=bool(shared))
        # Если в контакте есть ссылка на профиль MAX — запомним её для кнопки «Написать»
        profile_link = extract_profile_link(text)
        if profile_link:
            try:
                set_user_profile_link(user_id, profile_link)
            except Exception:
                logger.exception("Не удалось сохранить ссылку на профиль %s", user_id)
        fsm.set_state(user_id, S.SELLER_PHOTOS, photos=[])
        await edit(
            msg_id, api,
            f"Пришли до {MAX_PHOTOS_PER_LISTING} фото (или пропусти).\nЗагружено: 0/{MAX_PHOTOS_PER_LISTING}",
            kb_photos(),
        )
        return

    # ---------- ФОТО ----------
    if state == S.SELLER_PHOTOS:
        # Храним только то, что API примет при повторной отправке (token или url):
        # исходный payload содержит лишние поля и вложение отклонялось.
        # Если token не распознали — сохраняем payload как есть, чтобы не потерять фото.
        new_photos = []
        for att in attachments:
            if att.get("type") not in ("image", "photo"):
                continue
            payload_obj = att.get("payload")
            stored = photo_payload_for_storage(payload_obj)
            if stored:
                new_photos.append(stored)
            else:
                logger.warning("Не распознал фото во вложении: %r", payload_obj)
        if not new_photos:
            if text:
                await edit(
                    msg_id, api,
                    "Пришли фото или нажми «Пропустить»/«Готово».\n"
                    f"Загружено: {len(data.get('photos', []))}/{MAX_PHOTOS_PER_LISTING}",
                    kb_photos(),
                )
            return
        current = list(data.get("photos", []))
        for p in new_photos:
            if len(current) >= MAX_PHOTOS_PER_LISTING:
                break
            if p not in current:
                current.append(p)
        fsm.update_data(user_id, photos=current)
        text_out = (
            f"Принято. Загружено: {len(current)}/{MAX_PHOTOS_PER_LISTING}"
            + ("\nМожно добавить ещё или нажать «Готово»." if len(current) < MAX_PHOTOS_PER_LISTING
               else "\nЛимит достигнут. Нажми «Готово».")
        )
        await edit(msg_id, api, text_out, kb_photos())
        return


# ==================== Экраны предпросмотра и управления ====================

def _paid_sections_note(data: dict, cities_ids: list) -> str:
    """Предупреждение в предпросмотре: размещение в этих разделах платное.

    Продавец должен увидеть цену до подачи — иначе оплата после модерации
    становится неприятной неожиданностью.
    """
    category_id = data.get("subcategory_id") or data.get("category_id")
    if not category_id or not cities_ids:
        return ""
    try:
        from models import find_placement_price, get_channel

        prices = []
        for channel_id in cities_ids:
            price = find_placement_price(channel_id, category_id)
            if price:
                channel = get_channel(channel_id) or {}
                prices.append((channel.get("title") or str(channel_id), price))
    except Exception:
        logger.exception("Не удалось проверить платное размещение для разделов")
        return ""
    if not prices:
        return ""
    lines = "\n".join(f"• {title} — {price:g} ₽" for title, price in prices)
    return (
        "💳 В выбранных разделах размещение платное (разово, за объявление):\n"
        f"{lines}\n"
        "Оплата — после проверки модератором: объявление выйдет в канал только "
        "после неё."
    )


async def _render_preview(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    _, data, _ = fsm.get_state(user_id)
    title = data.get("title", "")
    price = data.get("price")
    description = data.get("description")
    contact = data.get("contact_info", "")
    photos = data.get("photos", []) or []
    cities_ids = data.get("selected_cities", []) or []

    all_channels = {c["channel_id"]: c["city"] for c in get_active_channels()}
    city_names = ", ".join(all_channels.get(cid, str(cid)) for cid in cities_ids)

    text = (
        "Проверь объявление:\n\n"
        f"📦 {title}\n"
        f"💰 {fmt_price(price)}\n"
    )
    if description:
        text += f"📝  {description}\n"
    text += f"📞  {contact}\n"
    text += f"📷 Фото: {len(photos)}\n"
    text += f"🌍 Города: {city_names}"

    # Платное размещение: продавец должен знать цену до подачи, а не после модерации
    paid_note = _paid_sections_note(data, cities_ids)
    if paid_note:
        text += f"\n\n{paid_note}"

    # Один вызов: фото + клавиатура вместе
    attachments = photos_to_attachments(photos) + [kb_listing_preview()]
    await api.update_message(msg_id, text, attachments=attachments)


async def _notify_moderators(api: MaxAPI, seller_id: int, data: dict) -> None:
    """Сообщает владельцу, модераторам городов и админу о новом объявлении в очереди.

    Продавца пропускаем: он и так знает, что только что подал объявление.
    Админ получает уведомление всегда — даже если у канала нет владельца и
    модераторов (иначе очередь никто не увидит). У кого включён тихий режим —
    уведомление не получит (utils/notify.py).
    """
    title = data.get("title") or "объявление"
    price = fmt_price(data.get("price"))
    for ch_id in data.get("selected_cities") or []:
        text = (
            f"📥 Новое объявление в очереди «{notify.channel_label(ch_id)}»\n\n"
            f"📦 {title}\n💰 {price}"
        )
        try:
            # Плашка без кнопок: очередь открывается из меню, а не из уведомления
            await notify.notify_channel_staff(api, ch_id, text, skip_user_id=seller_id)
        except Exception:
            logger.exception("Не удалось уведомить модераторов канала %s", ch_id)
        # Админу — такая же плашка
        if ADMIN_USER_ID and ADMIN_USER_ID != seller_id:
            try:
                if not is_muted(ADMIN_USER_ID, ch_id):
                    await notify.send_warning(api, ADMIN_USER_ID, text)
            except Exception:
                logger.exception("Не удалось уведомить админа о новом объявлении")


async def _publish_listing(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Публикует объявление и в любом случае отвечает продавцу.

    Любая ошибка (БД, сеть) превращается в понятную плашку: раньше исключение
    оставляло продавца вообще без ответа, и было непонятно, приняли объявление или нет.
    """
    try:
        await _publish_listing_impl(user_id, api, msg_id)
    except Exception:
        logger.exception("Не удалось сохранить объявление пользователя %s", user_id)
        try:
            await notify.send_warning(
                api, user_id,
                "⚠️ Не удалось сохранить объявление — что-то пошло не так на стороне бота.\n"
                "Попробуй подать ещё раз или напиши администратору.",
            )
        except Exception:
            logger.exception("Не удалось даже предупредить продавца %s", user_id)
        fsm.clear(user_id)


async def _publish_listing_impl(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    _, data, _ = fsm.get_state(user_id)
    if not data.get("selected_cities") or not data.get("title"):
        fsm.clear(user_id)
        await notify.send_warning(api, user_id, "⚠️  Что-то потерялось. Начни заново.")
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return
    if is_user_blocked(user_id):
        fsm.clear(user_id)
        await notify.send_warning(
            api, user_id, "🚫 Подача объявлений заблокирована администратором.",
        )
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return

    if not can_create_listing(user_id):
        fsm.clear(user_id)
        await notify.send_warning(
            api, user_id, f"❌ Лимит {MAX_LISTINGS_PER_SELLER} активных объявлений.",
        )
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return

    category_id = data.get("subcategory_id") or data.get("category_id")
    listing_id = create_listing(
        seller_id=user_id,
        category_id=category_id,
        title=data["title"],
        description=data.get("description"),
        price=data.get("price"),
        contact_info=data["contact_info"],
        contact_shared=bool(data.get("contact_shared")),
    )
    for ch_id in data["selected_cities"]:
        attach_listing_to_channel(listing_id, ch_id)
    for i, photo_payload in enumerate(data.get("photos", []) or []):
        add_listing_photo(listing_id, photo_payload, i)

    await _notify_moderators(api, user_id, data)

    fsm.clear(user_id)
    from handlers import menu as menu_handler

    await menu_handler.show_warning_with_menu(
        user_id, api, msg_id,
        "✅ Объявление отправлено на модерацию.\n"
        "Ты получишь уведомление после проверки модератором.\n\n"
        "💡 Твои сообщения с данными остались в истории чата — бот не может их удалять "
        "(ограничение MAX). Хочешь чистый чат:\n"
        "1. нажми на имя бота сверху\n"
        "2. в правом верхнем углу «…» → «Стереть переписку»\n"
        "3. нажми «Начать» — кнопка на том же экране\n\n"
        "Бот это переживёт: состояние сбросится, и он пришлёт меню заново.",
    )


async def _show_my_listings(user_id: int, api: MaxAPI, edit_msg_id: Optional[str] = None) -> None:
    """Список объявлений продавца — в живом экране."""
    from handlers import menu as menu_handler

    listings = get_seller_listings(user_id)
    if not listings:
        # Предупреждение — отдельной плашкой без кнопок, меню остаётся действием
        await menu_handler.show_warning_with_menu(
            user_id, api, edit_msg_id,
            "📋 Мои объявления\n\nУ тебя пока нет объявлений.\n"
            "Подать первое можно из главного меню.",
        )
        return
    rows: list = []
    for l in listings[:10]:
        status_mark = {
            "active": "🟢 ", "pending": "🟡 ", "paused": "⏸ ", "sold": "🔴 ", "rejected": "⚫",
        }.get(l["status"], "⚪")
        # Огонёк — чтобы продвижение было видно там, где продавец смотрит свои объявления
        promo_mark = "🔥 " if l.get("is_promoted") else ""
        label = f"{status_mark}{promo_mark}{l['title'][:30]}"
        rows.append([(label, f"myedit:{l['listing_id']}")])
    rows.append([("⬅️  Назад", "start_menu")])
    await render(
        user_id, api, edit_msg_id,
        f"📋 Мои объявления ({len(listings)}):", inline_kb(rows),
    )


def _pending_placement_payment(listing_id: int) -> Optional[dict]:
    """Незакрытая заявка на оплату размещения этого объявления (для карточки)."""
    try:
        rows = get_listing_channel_ids(listing_id)
    except Exception:
        logger.exception("Не удалось получить каналы объявления %s", listing_id)
        return None
    for channel_id in rows:
        try:
            payment = get_pending_placement_payment(listing_id, channel_id)
        except Exception:
            logger.exception("Не удалось проверить оплату размещения %s", listing_id)
            continue
        if payment:
            return payment
    return None


async def _render_listing_manage(
    user_id: int, api: MaxAPI, msg_id: Optional[str], listing_id: int, note: Optional[str] = None
) -> None:
    listing = get_listing(listing_id)
    if not listing or listing["seller_id"] != user_id:
        await notify.send_warning(api, user_id, "⚠️  Объявление не найдено.")
        return
    photos = get_listing_photos(listing_id)
    text = _fmt_listing_card(listing, photos_count=len(photos))
    if listing.get("is_promoted"):
        # Ярлык — первой строкой: иначе кажется, что объявление обычное, и «Выделить»
        # предлагается там, где уже оплачено
        text = f"🔥 ПОДНЯТО · в каталоге {promo_until_text(listing)}\n\n{text}"
    pay_payment = _pending_placement_payment(listing_id)
    if pay_payment:
        text += (
            f"\n💳 Ждёт оплаты размещения: {pay_payment.get('amount')} ₽ — "
            "после оплаты объявление выйдет в канал."
        )
    text += f"\n📊  Статус: {listing['status']}"
    if note:
        text = f"{note}\n\n{text}"
    kb = kb_listing_manage(
        listing_id,
        # Пока объявление поднято, «Выделить» не предлагаем: это уже оплачено
        promotion=PROMOTION_ENABLED and not listing.get("is_promoted"),
        pay_payment_id=pay_payment["payment_id"] if pay_payment else None,
    )
    attachments = photos_to_attachments(photos) + [kb]
    if msg_id:
        await api.update_message(msg_id, text, attachments=attachments)
