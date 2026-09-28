"""
Роль «Продавец». Полный FSM-сценарий подачи объявления + управление своими объявлениями.
"""
import logging
from typing import Optional

from config import (
    MAX_CITIES_PER_LISTING,
    MAX_PHOTOS_PER_LISTING,
    MAX_LISTINGS_PER_SELLER,
)
from max_api import MaxAPI
from models import (
    get_active_channels,
    get_root_categories,
    get_subcategories,
    get_listing,
    get_listing_photos,
    get_seller_listings,
    can_create_listing,
    create_listing,
    attach_listing_to_channel,
    add_listing_photo,
    mark_listing_sold,
    delete_listing,
    set_listing_message_id,
)
from keyboards import (
    kb_cities_toggle,
    kb_categories,
    kb_price,
    kb_skip_back,
    kb_photos,
    kb_listing_preview,
    kb_listing_manage,
    kb_back,
    inline_kb,
)
from utils import fsm
from utils.fsm import S

logger = logging.getLogger("bot.seller")


# ==================== Утилиты ====================

def _extract_source_chat_id(callback: dict) -> int | None:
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
    if isinstance(msg, dict):
        raw = msg.get("message_id")
    else:
        raw = resp.get("message_id")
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


def _fmt_listing_card(listing: dict, photos_count: int = 0) -> str:
    text = (
        f"📦 {listing['title']}\n"
        f"💰 {_fmt_price(listing.get('price'))}\n"
    )
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}\n"
    if photos_count:
        text += f"📷 Фото: {photos_count}"
    return text


async def _send_new(user_id: int, api: MaxAPI, text: str, keyboard: Optional[dict] = None) -> Optional[int]:
    att = [keyboard] if keyboard else None
    resp = await api.send_message(user_id=user_id, text=text, attachments=att)
    return _extract_message_id(resp)


async def _edit(msg_id: Optional[int], api: MaxAPI, text: str, keyboard: Optional[dict] = None) -> None:
    if msg_id is None:
        return
    att = [keyboard] if keyboard else None
    await api.update_message(msg_id, text, attachments=att)


# ==================== Экраны продавца ====================

async def _render_city_screen(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    state, data, _ = fsm.get_state(user_id)
    cities = get_active_channels()
    # Фильтруем те, что на паузе
    cities = [c for c in cities if c["is_active"] and not c["is_paused"]]
    selected = data.get("selected_cities", [])
    text = (
        "Привет! Я помогу подать объявление.\n"
        f"Выбери город (можно несколько, максимум {MAX_CITIES_PER_LISTING}):"
    )
    kb = kb_cities_toggle(cities, selected)
    await _edit(msg_id, api, text, kb)


async def _render_category_screen(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    cats = get_root_categories()
    if not cats:
        await _edit(msg_id, api, "⚠️  Категории ещё не настроены администратором.", kb_back())
        return
    kb = kb_categories(cats, prefix="seller_cat")
    await _edit(msg_id, api, "Выбери категорию:", kb)


async def _render_subcategory_screen(user_id: int, api: MaxAPI, msg_id: Optional[int], parent_id: int) -> None:
    subs = get_subcategories(parent_id)
    if not subs:
        # Если подкатегорий нет — сразу идём к названию
        fsm.set_state(user_id, S.SELLER_TITLE)
        await _edit(msg_id, api, "Напиши название объявления (3–100 символов):", kb_back())
        return
    kb = kb_categories(subs, prefix="seller_subcat")
    await _edit(msg_id, api, "Выбери подкатегорию:", kb)


# ==================== Точки входа ====================

async def on_command(command: str, message: dict, api: MaxAPI) -> None:
    """Текстовые команды (например, «Мои объявления»)."""
    user_id = (message.get("sender") or {}).get("user_id")
    if command == "my_listings":
        await _show_my_listings(user_id, api)


async def on_callback(callback: dict, api: MaxAPI) -> None:
    """Обработка callback-кнопок продавца."""
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    # ID сообщения, к которому привязана кнопка (для редактирования)
    cb_message = callback.get("message") or {}
    cb_msg_id = cb_message.get("message_id")
    try:
        cb_msg_id = int(cb_msg_id) if cb_msg_id else None
    except (TypeError, ValueError):
        cb_msg_id = None

    state, data, fsm_msg_id = fsm.get_state(user_id)

    # ---------- ВХОД ИЗ КАНАЛА ----------
    if payload == "seller_start":
        if not can_create_listing(user_id):
            await _send_new(
            user_id, api,
            f"❌ Достигнут лимит: {MAX_LISTINGS_PER_SELLER} активных объявлений.\n"
            f"Удали одно из существующих через «📋 Мои объявления».",
            )
            return

        fsm.clear(user_id)

        # Определяем исходный канал из callback
        source_chat_id = _extract_source_chat_id(callback)
        initial_cities: list[int] = []
        if source_chat_id:
            from models import get_channel
            ch = get_channel(source_chat_id)
            if ch and ch["is_active"] and not ch["is_paused"]:
                initial_cities = [source_chat_id]

        fsm.set_state(user_id, S.SELLER_CITY, selected_cities=initial_cities)
        msg_id = await _send_new(user_id, api, "Загружаю…")
        if msg_id is None:
            logger.error("Не удалось получить message_id PM для user=%s", user_id)
            return
        fsm.set_msg_id(user_id, msg_id)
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
                # Мягко сообщаем об ошибке — редактируем текст того же сообщения
                await _edit(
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
        if not data.get("selected_cities"):
            return
        fsm.set_state(user_id, S.SELLER_CATEGORY)
        await _render_category_screen(user_id, api, msg_id)
        return

    if payload == "cancel":
        fsm.clear(user_id)
        await _edit(msg_id, api, "❌ Подача объявления отменена.")
        return

    # ---------- ЭКРАН КАТЕГОРИИ ----------
    if payload.startswith("seller_cat:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(user_id, category_id=cat_id)
        fsm.set_state(user_id, S.SELLER_SUBCATEGORY)
        await _render_subcategory_screen(user_id, api, msg_id, cat_id)
        return

    # ---------- ЭКРАН ПОДКАТЕГОРИИ ----------
    if payload.startswith("seller_subcat:"):
        try:
            sub_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.update_data(user_id, subcategory_id=sub_id)
        fsm.set_state(user_id, S.SELLER_TITLE)
        await _edit(msg_id, api, "Напиши название объявления (3–100 символов):", kb_back())
        return

    # ---------- ВОЗВРАТ НАЗАД ----------
    if payload == "back":
        # Универсальная кнопка «назад» — ведёт на предыдущий экран по state
        if state == S.SELLER_SUBCATEGORY:
            fsm.set_state(user_id, S.SELLER_CATEGORY)
            await _render_category_screen(user_id, api, msg_id)
        elif state == S.SELLER_TITLE:
            # Возврат на подкатегорию
            parent = data.get("category_id")
            if parent:
                fsm.set_state(user_id, S.SELLER_SUBCATEGORY)
                await _render_subcategory_screen(user_id, api, msg_id, parent)
            else:
                fsm.set_state(user_id, S.SELLER_CATEGORY)
                await _render_category_screen(user_id, api, msg_id)
        elif state == S.SELLER_PRICE:
            fsm.set_state(user_id, S.SELLER_TITLE)
            await _edit(msg_id, api, "Напиши название объявления (3–100 символов):", kb_back())
        elif state == S.SELLER_DESCRIPTION:
            fsm.set_state(user_id, S.SELLER_PRICE)
            await _edit(
                msg_id, api,
                "Укажи цену (только число, в рублях) или выбери «Бесплатно»:",
                kb_price(),
            )
        elif state == S.SELLER_CONTACT:
            fsm.set_state(user_id, S.SELLER_DESCRIPTION)
            await _edit(
                msg_id, api, "Добавь описание (или пропусти):",
                kb_skip_back(),
            )
        elif state == S.SELLER_PHOTOS:
            fsm.set_state(user_id, S.SELLER_CONTACT)
            await _edit(msg_id, api, "Напиши контакт для связи:", kb_back())
        return

    # ---------- ЭКРАН ЦЕНЫ ----------
    if payload == "price_free":
        fsm.update_data(user_id, price=0)
        fsm.set_state(user_id, S.SELLER_DESCRIPTION)
        await _edit(msg_id, api, "Добавь описание (или пропусти):", kb_skip_back())
        return

    # ---------- ПРОПУСК ----------
    if payload == "skip":
        # Работает на экране описания
        if state == S.SELLER_DESCRIPTION:
            fsm.update_data(user_id, description=None)
            fsm.set_state(user_id, S.SELLER_CONTACT)
            await _edit(msg_id, api, "Напиши контакт для связи:", kb_back())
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
        await _edit(msg_id, api, "❌ Подача объявления отменена.")
        return

    if payload == "listing_edit":
        # Возврат на категорию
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

    if payload.startswith("mydel:"):
        try:
            lid = int(payload.split(":", 1)[1])
        except ValueError:
            return
        listing = get_listing(lid)
        if listing and listing["seller_id"] == user_id:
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
            mark_listing_sold(lid)
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return

    if payload == "back_to_list":
        await _show_my_listings(user_id, api, edit_msg_id=msg_id)
        return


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
    attachments = message.get("attachments") or []

    # ---------- НАЗВАНИЕ ----------
    if state == S.SELLER_TITLE:
        if len(text) < 3 or len(text) > 100:
            # Невалидно — подсказка в том же сообщении
            await _edit(
                msg_id, api,
                f"❌ Название должно быть 3–100 символов. Ты ввёл: {len(text)}.\nПопробуй снова:",
                kb_back(),
            )
            return
        fsm.update_data(user_id, title=text)
        fsm.set_state(user_id, S.SELLER_PRICE)
        await _edit(
            msg_id, api,
            "Укажи цену (только число, в рублях) или выбери «Бесплатно»:",
            kb_price(),
        )
        return

    # ---------- ЦЕНА ----------
    if state == S.SELLER_PRICE:
        try:
            price = float(text.replace(",", ".").replace(" ", "").replace("₽", ""))
            if price < 0:
                raise ValueError
        except (TypeError, ValueError):
            await _edit(
                msg_id, api,
                "❌ Не похоже на число. Введи цену цифрами (например, 1500) или нажми «Бесплатно»:",
                kb_price(),
            )
            return
        fsm.update_data(user_id, price=price)
        fsm.set_state(user_id, S.SELLER_DESCRIPTION)
        await _edit(msg_id, api, "Добавь описание (или пропусти):", kb_skip_back())
        return

    # ---------- ОПИСАНИЕ ----------
    if state == S.SELLER_DESCRIPTION:
        fsm.update_data(user_id, description=text or None)
        fsm.set_state(user_id, S.SELLER_CONTACT)
        await _edit(msg_id, api, "Напиши контакт для связи (например, @username или телефон):", kb_back())
        return

    # ---------- КОНТАКТ ----------
    if state == S.SELLER_CONTACT:
        if len(text) < 3:
            await _edit(
                msg_id, api,
                "❌ Контакт слишком короткий. Напиши ещё раз (минимум 3 символа):",
                kb_back(),
            )
            return
        fsm.update_data(user_id, contact_info=text)
        fsm.set_state(user_id, S.SELLER_PHOTOS, photos=[])
        await _edit(
            msg_id, api,
            f"Пришли до {MAX_PHOTOS_PER_LISTING} фото (или пропусти).\nЗагружено: 0/{MAX_PHOTOS_PER_LISTING}",
            kb_photos(),
        )
        return

    # ---------- ФОТО ----------
    if state == S.SELLER_PHOTOS:
        # Извлекаем новые фото из attachments
        new_photos = []
        for att in attachments:
            if att.get("type") == "image":
                payload = att.get("payload") or {}
                file_id = payload.get("photo_id") or payload.get("file_id") or payload.get("url")
                if file_id:
                    new_photos.append(str(file_id))
        if not new_photos:
            # Если текст, а не фото — подсказка
            if text:
                await _edit(
                    msg_id, api,
                    f"Пришли фото или нажми «Пропустить»/«Готово».\n"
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
        await _edit(msg_id, api, text_out, kb_photos())
        return


# ==================== Экраны предпросмотра и управления ====================

async def _render_preview(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    state, data, _ = fsm.get_state(user_id)
    title = data.get("title", "")
    price = data.get("price")
    description = data.get("description")
    contact = data.get("contact_info", "")
    photos = data.get("photos", []) or []
    cities_ids = data.get("selected_cities", []) or []

    # Названия городов
    all_channels = {c["channel_id"]: c["city"] for c in get_active_channels()}
    city_names = ", ".join(all_channels.get(cid, str(cid)) for cid in cities_ids)

    text = (
        "Проверь объявление:\n\n"
        f"📦 {title}\n"
        f"💰 {_fmt_price(price)}\n"
    )
    if description:
        text += f"📝  {description}\n"
    text += f"📞  {contact}\n"
    text += f"📷 Фото: {len(photos)}\n"
    text += f"🌍 Города: {city_names}"

    attachments = _photos_to_attachments(photos) + [kb_listing_preview()]
    await _edit(msg_id, api, text, keyboard=None)
    # Отдельно: из-за особенности API прикрепляем фото + клавиатуру
    if msg_id:
        await api.update_message(msg_id, text, attachments=attachments)


async def _publish_listing(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    state, data, _ = fsm.get_state(user_id)
    if not data.get("selected_cities") or not data.get("title"):
        await _edit(msg_id, api, "⚠️  Что-то потерялось. Начни заново.", kb_back())
        fsm.clear(user_id)
        return
    if not can_create_listing(user_id):
        await _edit(msg_id, api, f"❌ Лимит {MAX_LISTINGS_PER_SELLER} активных объявлений.", kb_back())
        fsm.clear(user_id)
        return

    category_id = data.get("subcategory_id") or data.get("category_id")
    listing_id = create_listing(
        seller_id=user_id,
        category_id=category_id,
        title=data["title"],
        description=data.get("description"),
        price=data.get("price"),
        contact_info=data["contact_info"],
    )
    for ch_id in data["selected_cities"]:
        attach_listing_to_channel(listing_id, ch_id)
    for i, photo_id in enumerate(data.get("photos", []) or []):
        add_listing_photo(listing_id, photo_id, i)

    fsm.clear(user_id)
    await _edit(
        msg_id, api,
        "✅ Объявление отправлено на модерацию.\n"
        "Ты получишь уведомление после проверки модератором.",
    )


async def _show_my_listings(user_id: int, api: MaxAPI, edit_msg_id: Optional[int] = None) -> None:
    listings = get_seller_listings(user_id)
    if not listings:
        text = "У тебя пока нет объявлений."
        if edit_msg_id:
            await _edit(edit_msg_id, api, text)
        else:
            await _send_new(user_id, api, text)
        return
    rows: list[list[tuple[str, str]]] = []
    for l in listings[:10]:
        status_mark = {
            "active": "🟢 ", "pending": "🟡 ", "sold": "🔴 ", "rejected": "⚫",
        }.get(l["status"], "⚪")
        label = f"{status_mark} {l['title'][:30]}"
        rows.append([(label, f"myedit:{l['listing_id']}")])
    text = f"Твои объявления ({len(listings)}):"
    kb = inline_kb(rows)
    if edit_msg_id:
        await _edit(edit_msg_id, api, text, kb)
    else:
        await _send_new(user_id, api, text, kb)


async def _render_listing_manage(user_id: int, api: MaxAPI, msg_id: Optional[int], listing_id: int) -> None:
    listing = get_listing(listing_id)
    if not listing or listing["seller_id"] != user_id:
        await _edit(msg_id, api, "⚠️  Объявление не найдено.", kb_back())
        return
    photos = get_listing_photos(listing_id)
    text = _fmt_listing_card(listing, photos_count=len(photos))
    text += f"\n📊  Статус: {listing['status']}"
    kb = kb_listing_manage(listing_id)
    attachments = _photos_to_attachments(photos) + [kb]
    if msg_id:
        await api.update_message(msg_id, text, attachments=attachments)