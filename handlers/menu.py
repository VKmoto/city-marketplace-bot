"""Главное меню в личке: приветствие, возврат в меню и текст вне сценария.

Меню показывается тремя путями, чтобы после очистки чата или перезапуска бота
пользователь не оставался без кнопок:

- событие «Начать» (`bot_started`) — приветствие;
- команда в чате: `/start`, `start`, `меню`, `начать`, `старт`;
- любое сообщение вне сценария (FSM в состоянии idle) — «не понял, вот меню».
"""
import logging
import re
from typing import Optional

from config import ADMIN_USER_ID
from max_api import MaxAPI
from models import get_channel, is_admin, user_is_moderator
from keyboards import kb_main_menu
from utils import fsm
from utils.common import extract_message_id, render, replace_screen, send_new
from utils.fsm import S

logger = logging.getLogger("bot.menu")

GREETING = "👋  Привет! Я бот городской барахолки.\nВыбери, что хочешь сделать:"
MENU_PROMPT = "Выбери раздел:"
# Команды, которые всегда возвращают в меню и сбрасывают текущий сценарий
MENU_COMMANDS = {"start", "menu", "меню", "начать", "старт", "привет", "hi", "hello"}


def _roles(user_id: int) -> tuple[bool, bool]:
    """Возвращает (админ, модератор) — какие панели показывать в главном меню."""
    try:
        return (
            bool(is_admin(user_id) or user_id == ADMIN_USER_ID),
            bool(user_is_moderator(user_id)),
        )
    except Exception:
        logger.exception("Не удалось определить роли пользователя %s", user_id)
        return user_id == ADMIN_USER_ID, False


def _menu_keyboard(user_id: int) -> dict:
    is_adm, is_mod = _roles(user_id)
    return kb_main_menu(
        is_admin=is_adm, is_moderator=is_mod, channel_link=_return_channel_link(user_id)
    )


def _return_channel_link(user_id: int) -> str:
    """Ссылка на канал, откуда человек пришёл по шапке (для кнопки «Вернуться»).

    Ссылку канала отдаёт `GET /chats/{chatId}` (поле `link`); сохраняем её при
    добавлении канала. Если человек пришёл не из канала или ссылки нет — кнопки нет.
    """
    try:
        _, data, _ = fsm.get_state(user_id)
        chat_id = data.get("from_channel_id")
        if not chat_id:
            return ""
        channel = get_channel(int(chat_id))
        return str((channel or {}).get("link") or "")
    except Exception:
        logger.exception("Не удалось получить ссылку канала для %s", user_id)
        return ""


def main_menu_keyboard(user_id: int) -> dict:
    """Главное меню пользователя — для экранов, которые его заменяют."""
    return _menu_keyboard(user_id)


async def notify_and_render(
    user_id: int,
    api: MaxAPI,
    msg_id,
    warning: str,
    text: str,
    keyboard: Optional[dict] = None,
) -> None:
    """Плашка-предупреждение отдельным сообщением + экран с действиями.

    Единый образец для «информации без действий»: сообщение уходит вниз, без кнопок,
    и исчезает при следующем нажатии; кнопки остаются в действии (меню, панель,
    список), а не приклеиваются к тексту предупреждения.
    """
    from utils import notify

    await notify.send_warning(api, user_id, warning)
    await render(user_id, api, msg_id, text, keyboard)


async def show_warning_with_menu(
    user_id: int,
    api: MaxAPI,
    msg_id,
    warning: str,
    title: str = "Выбери раздел:",
) -> None:
    """Предупреждение отдельной плашкой, действие — главное меню."""
    await notify_and_render(user_id, api, msg_id, warning, title, _menu_keyboard(user_id))


def is_menu_command(text: str) -> bool:
    """Текст — команда «покажи меню» (например, /start или «меню»)?"""
    return (text or "").strip().lower().lstrip("/") in MENU_COMMANDS


async def send_main_menu(
    user_id: int, api: MaxAPI, text: str = MENU_PROMPT, reset: bool = False
) -> None:
    """Присылает главное меню, заменяя прежний экран.

    Раньше меню всегда уходило новым сообщением, поэтому после каждого перезапуска
    в чате копились одинаковые меню. Теперь прежний экран удаляется (его mid берётся
    из FSM или из базы — она переживает перезапуск), а новое меню занимает его место.
    """
    await replace_screen(user_id, api, text, _menu_keyboard(user_id), reset=reset)


async def on_bot_started(update: dict, api: MaxAPI) -> None:
    """Пользователь нажал «Начать» в профиле бота.

    «Начать» = показать меню заново. Старый экран удаляем и присылаем новый: после
    очистки переписки прежнее сообщение в чате отсутствует, но `PUT /messages`
    всё равно отвечает успехом — и пользователь не увидел бы ничего.

    Если пришли по ссылке-кнопке «Пожаловаться» (start=report_<id>), сразу открываем
    причины жалобы на это объявление.
    """
    user = update.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    payload = str(update.get("payload") or update.get("start_payload") or "")
    target = _start_payload_target(payload)
    # Пришли из шапки канала — запоминаем, куда вернуть человека кнопкой в меню
    channel_id = _channel_from_payload(payload)
    if channel_id:
        fsm.update_data(user_id, from_channel_id=channel_id)
    if target:
        kind, listing_id = target
        await replace_screen(user_id, api, "Загружаю…", None, reset=True)
        from handlers import buyer as buyer_handler

        live_msg_id = fsm.get_state(user_id)[2]
        if kind == "report":
            await buyer_handler._render_report_reasons(user_id, api, live_msg_id, listing_id)
        else:
            await buyer_handler._render_similar(user_id, api, live_msg_id, listing_id)
        if channel_id:
            fsm.update_data(user_id, from_channel_id=channel_id)
        return

    # Клавиатуру собираем до сброса состояния (в ней нужна ссылка на канал),
    # а сам канал запоминаем заново уже после clear()
    keyboard = _menu_keyboard(user_id)
    await replace_screen(user_id, api, GREETING, keyboard, reset=True)
    if channel_id:
        fsm.update_data(user_id, from_channel_id=channel_id)


def _channel_from_payload(payload: str) -> Optional[int]:
    """ch_-1001234567890 → -1001234567890 (переход из шапки канала)."""
    if not payload.startswith("ch_"):
        return None
    raw = payload[3:].strip()
    return int(raw) if re.fullmatch(r"-?\d+", raw) else None


def _start_payload_target(payload: str):
    """report_123 / similar_123 → ('report'|'similar', 123). Иначе None."""
    for prefix, kind in (("report_", "report"), ("similar_", "similar")):
        if payload.startswith(prefix):
            raw = payload[len(prefix):].strip()
            return (kind, int(raw)) if raw.isdigit() else None
    return None


def _report_listing_from_payload(payload: str) -> Optional[int]:
    """Оставлено для совместимости: report_123 → 123."""
    target = _start_payload_target(payload)
    return target[1] if target and target[0] == "report" else None

async def on_text(user_id: int, api: MaxAPI, text: str, state: str) -> bool:
    """Текст вне сценария: показываем меню, чтобы было чем продолжить.

    Возвращает True, если ответили пользователю.
    """
    if is_menu_command(text):
        await send_main_menu(user_id, api, "🔄  Начнём заново.\n\n" + MENU_PROMPT, reset=True)
        return True
    if state == S.IDLE:
        await send_main_menu(user_id, api, "Не понял сообщение — вот меню.\n\n" + MENU_PROMPT)
        return True
    return False


async def cleanup_service_messages(api: MaxAPI, user_id: int) -> None:
    """Удаляет ранее присланные сервисные сообщения.

    Вызывается при любом действии пользователя: сводки и уведомления «живут» до
    следующего нажатия кнопки, поэтому чат не зарастает старыми сводками.
    Живой экран не трогаем никогда: иначе можно остаться с пустым чатом.
    """
    _, _, live = fsm.get_state(user_id)
    for mid in fsm.pop_service_msgs(user_id):
        if live and str(live) == str(mid):
            logger.warning("Сервисное сообщение совпало с живым экраном %s — не удаляю", mid)
            continue
        try:
            await api.delete_message(mid)
        except Exception:
            logger.warning("Не удалось удалить сервисное сообщение %s", mid)


async def _dismiss(callback: dict, api: MaxAPI, user_id: int) -> None:
    """Закрывает сервисное сообщение: удаляет его и не трогает живой экран."""
    message = callback.get("message") or {}
    mid = extract_message_id({"message": message})
    _, _, live = fsm.get_state(user_id)
    ids = fsm.pop_service_msgs(user_id)
    if mid and str(mid) not in ids:
        ids.append(str(mid))
    for item in ids:
        if live and str(live) == str(item):
            # Это не служебная плашка, а текущий экран — удалять нельзя
            logger.warning("Попытка закрыть живой экран %s — пропускаю", item)
            continue
        try:
            deleted = await api.delete_message(item)
        except Exception:
            deleted = False
            logger.exception("Не удалось удалить сервисное сообщение %s", item)
        if not deleted and str(item) == str(mid):
            # Удалить не получилось — хотя бы убираем кнопки
            await api.update_message(item, "✅ Закрыто.")


async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    if payload == "dismiss":
        await _dismiss(callback, api, user_id)
        return

    if payload in ("start_menu", "back"):
        _, _, msg_id = fsm.get_state(user_id)
        if payload == "start_menu":
            # Возврат в меню сбрасывает незавершённый сценарий
            fsm.clear(user_id)
        await render(user_id, api, msg_id, "Выбери раздел:", _menu_keyboard(user_id))
