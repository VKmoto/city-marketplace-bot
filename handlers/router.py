"""Диспетчер апдейтов. Без текстовых команд — только кнопки."""
import logging
from utils import fsm
from utils.fsm import S
from middlewares.rate_limiter import is_rate_limited
from models import upsert_user

logger = logging.getLogger("bot.router")

CALLBACK_ROUTES = [
    # Общие
    ("start_menu", "menu"),
    ("seller_start", "seller"),
    ("my_listings", "seller"),
    # Продавец
    ("sel_city:", "seller"),
    ("cities_done", "seller"),
    ("cancel", "seller"),
    ("seller_cat:", "seller"),
    ("seller_subcat:", "seller"),
    ("price_free", "seller"),
    ("skip", "seller"),
    ("photos_skip", "seller"),
    ("photos_done", "seller"),
    ("listing_publish", "seller"),
    ("listing_edit", "seller"),
    ("listing_cancel", "seller"),
    ("myedit:", "seller"),
    ("mydel:", "seller"),
    ("mysold:", "seller"),
    ("back_to_list", "seller"),
    # Покупатель
    ("buyer_", "buyer"),
    ("contact:", "buyer"),
    ("page:", "buyer"),
    # Админ/модератор
    ("admin_", "admin"),
    ("mod_", "moderator"),
    ("modq_", "moderator"),
    ("stats_", "admin"),
]


def _safe_upsert_user(user_id: int, user_obj: dict) -> None:
    try:
        name = user_obj.get("name") or user_obj.get("username") or user_obj.get("first_name")
        upsert_user(user_id, name)
    except Exception:
        logger.exception("upsert_user failed for %s", user_id)


def _extract_chat_id_from_callback(callback: dict) -> int | None:
    """Достаёт chat_id из callback.message.chat.chat_id (если нажатие было в канале)."""
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    raw = chat.get("chat_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def handle_callback(callback: dict, api) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    if is_rate_limited(user_id, "callback", max_requests=15, window_seconds=30):
        logger.warning("Rate limit callback для user_id=%s", user_id)
        return

    _safe_upsert_user(user_id, user)

    # chat_id канала, из которого нажата кнопка (если применимо)
    source_chat_id = _extract_chat_id_from_callback(callback)

    state, _, _ = fsm.get_state(user_id)

    # Универсальная кнопка "back"
    if payload == "back":
        module_name = "buyer" if state.startswith("buyer_") else "seller"
        try:
            module = __import__(f"handlers.{module_name}", fromlist=["on_callback"])
            await module.on_callback(callback, api)
        except Exception:
            logger.exception("Ошибка в %s.on_callback (back)", module_name)
        return

    # Роутинг
    handler_name = None
    for prefix, name in CALLBACK_ROUTES:
        if payload == prefix or payload.startswith(prefix):
            handler_name = name
            break

    if handler_name is None:
        logger.debug("Неизвестный callback payload: %s", payload)
        return

    try:
        module = __import__(f"handlers.{handler_name}", fromlist=["on_callback"])
        await module.on_callback(callback, api)
    except Exception:
        logger.exception("Ошибка в %s.on_callback (payload=%s)", handler_name, payload)


async def handle_message(message: dict, api) -> None:
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return

    if is_rate_limited(user_id, "message", max_requests=20, window_seconds=30):
        logger.warning("Rate limit message для user_id=%s", user_id)
        return

    _safe_upsert_user(user_id, sender)

    state, _, _ = fsm.get_state(user_id)

    # FSM продавца
    if state in (
        S.SELLER_TITLE, S.SELLER_PRICE, S.SELLER_DESCRIPTION,
        S.SELLER_CONTACT, S.SELLER_PHOTOS,
    ):
        try:
            from handlers import seller
            await seller.on_message(message, api)
        except Exception:
            logger.exception("Ошибка в seller.on_message")
        return

    # FSM покупателя
    if state in (S.BUYER_SEARCH, S.BUYER_MSG_TO_SELLER):
        try:
            from handlers import buyer
            await buyer.on_message(message, api)
        except Exception:
            logger.exception("Ошибка в buyer.on_message")
        return

    # FSM админа/модератора
    if state.startswith("admin_") or state.startswith("mod_"):
        try:
            if state.startswith("admin_"):
                from handlers import admin
                await admin.on_message(message, api)
            else:
                from handlers import moderator
                await moderator.on_message(message, api)
        except Exception:
            logger.exception("Ошибка в admin/moderator on_message")
        return

    # Fallback: ретрансляция ответа продавца покупателю
    try:
        from handlers import relay
        if await relay.try_relay_seller_reply(message, api):
            return
    except Exception:
        logger.exception("Ошибка в relay")

    logger.debug("Текст вне FSM от %s", user_id)