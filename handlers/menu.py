"""Главное меню в личке. Показывается при bot_started."""
import logging
from config import ADMIN_USER_ID
from max_api import MaxAPI
from models import is_admin, user_is_moderator
from keyboards import kb_main_menu
from utils import fsm
from utils.common import render, send_new

logger = logging.getLogger("bot.menu")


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
    return kb_main_menu(is_admin=is_adm, is_moderator=is_mod)


async def on_bot_started(update: dict, api: MaxAPI) -> None:
    """Пользователь нажал «Начать» в профиле бота."""
    user = update.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return
    fsm.clear(user_id)
    # Запоминаем mid меню: дальше экраны редактируют это же сообщение, а не плодят новые.
    new_id = await send_new(
        user_id, api,
        "👋  Привет! Я бот городской барахолки.\nВыбери, что хочешь сделать:",
        _menu_keyboard(user_id),
    )
    if new_id:
        fsm.set_msg_id(user_id, new_id)


async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return
    if payload in ("start_menu", "back"):
        # "back" на экране главного меню просто перерисовывает меню
        _, _, msg_id = fsm.get_state(user_id)
        await render(user_id, api, msg_id, "Выбери раздел:", _menu_keyboard(user_id))
