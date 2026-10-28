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
from utils import timefmt

logger = logging.getLogger("bot.notify")


def channel_label(channel_id: int) -> str:
    """«Название (город)» для текста уведомления."""
    try:
        ch = get_channel(channel_id)
        return f"{ch['title']} ({ch['city']})" if ch else str(channel_id)
    except Exception:
        logger.exception("Не удалось получить канал %s", channel_id)
        return str(channel_id)


async def purge_service_messages(api: MaxAPI, user_id: int) -> None:
    """Удаляет ранее присланные эфемерные сообщения пользователя.

    Общее правило: плашки живут до следующего действия пользователя (нажатие кнопки,
    любое сообщение бота при сбросе экрана) — и всё это время лежат в чате рядом.
    Новое информационное сообщение больше **не** удаляет предыдущее (решение
    владельца): иначе оплата и следующая за ней ошибка затирали друг друга.
    """
    from utils import fsm

    try:
        pending = fsm.pop_service_msgs(user_id)
    except Exception:
        logger.exception("Не удалось получить сервисные сообщения %s", user_id)
        return
    for mid in pending:
        try:
            await api.delete_message(mid)
        except Exception:
            logger.debug("Сервисное сообщение %s уже недоступно", mid)


async def send_service(
    api: MaxAPI,
    user_id: int,
    text: str,
    keyboard: Optional[dict] = None,
) -> bool:
    """Сервисное сообщение: эфемерная плашка, с кнопками только если заданы.

    Без `keyboard` уходит обычная информационная плашка без кнопок: она исчезает
    при следующем действии пользователя (нажатие любой кнопки или новое сообщение).
    Раньше по умолчанию добавлялась кнопка «✅ ОК» — но это лишнее действие, а если
    её обработчик не сработает, плашка остаётся в чате навсегда (так и вышло с
    «Оплата получена»). Кнопки передаём только там, где у плашки есть действие:
    «Открыть панель», «Добавить канал» и т. п.

    Возвращает True, если сообщение ушло.
    """
    if keyboard is None:
        return await send_warning(api, user_id, text)

    from utils import fsm
    from utils.common import extract_message_id

    try:
        resp = await api.send_message(user_id=user_id, text=text, attachments=[keyboard])
    except Exception:
        logger.exception("Не удалось отправить сервисное сообщение %s", user_id)
        return False
    mid = extract_message_id(resp)
    if mid:
        try:
            fsm.add_service_msg(user_id, mid)
        except Exception:
            logger.exception("Не удалось запомнить сервисное сообщение %s", mid)
    else:
        logger.warning("MAX не вернул mid сервисного сообщения для %s: %r", user_id, resp)
    return True


async def send_toast(
    api: MaxAPI, callback_id: Optional[str], text: str, user_id: Optional[int] = None
) -> bool:
    """Короткое подтверждение всплывающим уведомлением (тостом) вместо плашки.

    Тост виден пару секунд и исчезает — в чате не остаётся следа. Годится для
    «сохранено / не найдено / уже обработано», но **не** для того, что человеку нужно
    перечитать (причины отказа, инструкции, суммы).

    Доступно только как ответ на нажатие кнопки: MAX требует `callback_id`. Если его
    нет или тост не принят, отправляем обычную плашку — терять информацию нельзя.
    """
    if callback_id:
        try:
            if await api.answer_callback(str(callback_id), notification=text):
                return True
        except Exception:
            logger.debug("Тост для callback %s не отправлен", callback_id)
    if user_id:
        return await send_warning(api, user_id, text)
    return False


async def send_warning(api: MaxAPI, user_id: int, text: str) -> bool:
    """Предупреждение — отдельным сообщением БЕЗ кнопок.

    Такие сообщения не заменяют собой меню и не мешают навигации. Они копятся рядом
    с другими плашками и удаляются при следующем действии пользователя или при сбросе
    экрана (см. `handlers.menu.cleanup_service_messages`).
    """
    from utils import fsm
    from utils.common import extract_message_id

    try:
        resp = await api.send_message(user_id=user_id, text=text)
    except Exception:
        logger.exception("Не удалось отправить предупреждение %s", user_id)
        return False
    mid = extract_message_id(resp)
    if mid:
        try:
            fsm.add_service_msg(user_id, mid)
        except Exception:
            logger.exception("Не удалось запомнить предупреждение %s", mid)
    else:
        # Без mid плашку не удалить при следующем действии — она останется в чате,
        # поэтому случай стоит видеть в логе
        logger.warning("MAX не вернул mid предупреждения для %s: %r", user_id, resp)
    return True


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
    from utils import fsm
    from utils.common import extract_message_id

    sent = 0
    for person in get_channel_staff(channel_id):
        uid = person["user_id"]
        if skip_user_id and uid == skip_user_id:
            continue
        if is_muted(uid, channel_id):
            logger.debug("Тихий режим у %s в канале %s — уведомление пропущено", uid, channel_id)
            continue
        try:
            resp = await api.send_message(user_id=uid, text=text, attachments=attachments)
            sent += 1
            mid = extract_message_id(resp)
            if mid:
                fsm.add_service_msg(uid, mid)
        except Exception:
            logger.exception("Не удалось уведомить %s в канале %s", uid, channel_id)
    return sent


async def notify_owner_about_mute(
    api: MaxAPI, owner_id: int, moderator_id: int, channel_id: int, until
) -> None:
    """Сообщает владельцу, что модератор включил тихий режим (правило из договорённостей)."""
    stamp = timefmt.fmt(until)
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
    stamp = timefmt.fmt(until)
    return f"🔕 Тихий режим до {stamp}."
