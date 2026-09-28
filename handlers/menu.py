"""Главное меню в личке. Показывается при bot_started."""
import logging
from max_api import MaxAPI
from keyboards import kb_main_menu
from utils import fsm
from utils.fsm import S

logger = logging.getLogger("bot.menu")


async def on_bot_started(update: dict, api: MaxAPI) -> None:
    """Пользователь нажал «Начать» в профиле бота."""
    user = update.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return
    fsm.clear(user_id)
    await api.send_message(
        user_id=user_id,
        text="👋  Привет! Я бот городской барахолки.\nВыбери, что хочешь сделать:",
        attachments=[kb_main_menu()],
    )


async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return
    if payload == "start_menu":
        await api.send_message(
            user_id=user_id,
            text="Выбери раздел:",
            attachments=[kb_main_menu()],
        )