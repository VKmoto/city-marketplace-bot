"""Уведомления владельцу и модераторам канала с учётом тихого режима.

Правила тихого режима (согласованы с владельцем):
- владелец канала выключает уведомления только себе;
- модератор канала выключает их себе, но об этом сообщают владельцу канала;
- админ выключает уведомления себе, никого не уведомляя.
"""
import logging
from typing import Optional

from max_api import MaxAPI
from models import get_channel, get_channel_staff, get_mute_until, is_muted

logger = logging.getLogger("bot.notify")


def channel_label(channel_id: int) -> str:
    """«Название (город)» для текста уведомления."""
    try:
        ch = get_channel(channel_id)
        return f"{ch['title']} ({ch['city']})" if ch else str(channel_id)
    except Exception:
        logger.exception("Не удалось получить канал %s", channel_id)
        return str(channel_id)


async def notify_channel_staff(
    api: MaxAPI,
    channel_id: int,
    text: str,
    attachments: Optional[list] = None,
    skip_user_id: Optional[int] = None,
) -> int:
    """Уведомляет владельца и модераторов канала, кроме тех, у кого тихий режим.

    Возвращает число доставленных уведомлений.
    """
    sent = 0
    for person in get_channel_staff(channel_id):
        uid = person["user_id"]
        if skip_user_id and uid == skip_user_id:
            continue
        if is_muted(uid, channel_id):
            logger.debug("Тихий режим у %s в канале %s — уведомление пропущено", uid, channel_id)
            continue
        try:
            await api.send_message(user_id=uid, text=text, attachments=attachments)
            sent += 1
        except Exception:
            logger.exception("Не удалось уведомить %s в канале %s", uid, channel_id)
    return sent


async def notify_owner_about_mute(
    api: MaxAPI, owner_id: int, moderator_id: int, channel_id: int, until
) -> None:
    """Сообщает владельцу, что модератор включил тихий режим (правило из договорённостей)."""
    stamp = until.strftime("%d.%m %H:%M") if hasattr(until, "strftime") else str(until)
    try:
        await api.send_message(
            user_id=owner_id,
            text=(
                f"🔕 Модератор {moderator_id} включил тихий режим в канале "
                f"«{channel_label(channel_id)}» до {stamp}.\n\n"
                "Уведомления о новых объявлениях ему временно не приходят."
            ),
        )
    except Exception:
        logger.exception("Не удалось уведомить владельца %s о тихом режиме", owner_id)


def mute_status_text(user_id: int, channel_id: Optional[int] = None) -> str:
    """Строка состояния тихого режима для экрана настроек."""
    until = get_mute_until(user_id, channel_id)
    if not until:
        return "🔔 Уведомления включены."
    stamp = until.strftime("%d.%m %H:%M") if hasattr(until, "strftime") else str(until)
    return f"🔕 Тихий режим до {stamp}."
