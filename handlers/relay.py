"""
Ретрансляция сообщений. Работает в двух направлениях:
- покупатель → продавец (вызывается из buyer.py)
- продавец → покупатель (вызывается как fallback из router.py)
"""
import logging
from max_api import MaxAPI
from models import (
    get_listing,
    get_active_dialog_for_seller,
    save_message,
)
from utils import fsm
from utils.fsm import S

logger = logging.getLogger("bot.relay")


async def try_relay_seller_reply(message: dict, api: MaxAPI) -> bool:
    """
    Если отправитель — продавец с активным диалогом и без FSM-состояния,
    пересылает его текст покупателю. Возвращает True, если сообщение было обработано.
    """
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return False

    # Не вмешиваемся, если у пользователя активен FSM
    state, _, _ = fsm.get_state(user_id)
    if state != S.IDLE:
        return False

    body = message.get("body") or {}
    text = (body.get("text") or "").strip()
    if not text:
        return False

    # Ищем последний активный диалог, где этот пользователь — продавец
    dialog = get_active_dialog_for_seller(user_id)
    if not dialog:
        return False

    save_message(dialog["dialog_id"], user_id, text)

    listing = get_listing(dialog["listing_id"])
    title = listing["title"] if listing else "объявление"

    # Отправляем покупателю
    await api.send_message(
        user_id=dialog["buyer_id"],
        text=(
            f"💬  Ответ по объявлению «{title}»:\n\n"
            f"{text}\n\n"
            f"Чтобы ответить, просто напиши мне."
        ),
    )
    logger.info(
        "Ретрансляция: продавец %s → покупатель %s (dialog=%s)",
        user_id, dialog["buyer_id"], dialog["dialog_id"],
    )
    return True