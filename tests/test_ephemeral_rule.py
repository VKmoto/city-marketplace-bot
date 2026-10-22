"""Общее правило: эфемерные плашки не копятся и исчезают сами."""
import asyncio
from unittest.mock import AsyncMock

import handlers.menu as menu
import handlers.router as router
import bot as bot_module
from config import ADMIN_USER_ID
from utils import fsm, notify

UID = 93001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "new-toast"}}}
    api.delete_message.return_value = True
    api.update_message.return_value = True
    return api


def test_new_warning_removes_the_previous_one(fake_redis):
    """В чате живёт только последнее предупреждение."""
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "old-toast")

    _run(notify.send_warning(api, UID, "В этом разделе пока нет других объявлений"))

    api.delete_message.assert_awaited_once_with("old-toast")
    assert api.send_message.await_args.kwargs["text"].startswith("В этом разделе")


def test_service_message_removes_the_previous_warning(fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "old-toast")

    _run(notify.send_service(api, UID, "Сводка"))

    api.delete_message.assert_awaited_once_with("old-toast")


def test_incoming_message_clears_toasts(monkeypatch, fake_redis):
    """Тост исчезает и от обычного сообщения, а не только от кнопки."""
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "toast-1")
    monkeypatch.setattr(router, "_safe_upsert_user", lambda *a, **kw: None)
    monkeypatch.setattr(router, "module_by_state", lambda state: "menu")
    monkeypatch.setattr(menu, "on_text", AsyncMock(return_value=True))

    _run(router.handle_message({
        "sender": {"user_id": UID}, "body": {"text": "привет"},
    }, api))

    api.delete_message.assert_any_await("toast-1")


def test_screen_reset_purges_toasts(monkeypatch, fake_redis):
    """Сброс экрана (старт, вход по ссылке) не должен оставлять старые плашки."""
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "toast-2")
    monkeypatch.setattr(bot_module, "ADMIN_USER_ID", ADMIN_USER_ID)

    _run(menu.on_bot_started({"user": {"user_id": UID}}, api))

    api.delete_message.assert_any_await("toast-2")
