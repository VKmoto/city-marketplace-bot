"""Живой экран переживает перезапуск: mid хранится в базе, а не только в памяти."""
import asyncio
from unittest.mock import AsyncMock

import bot as bot_module
import models
from config import ADMIN_USER_ID
from utils import fsm


def _run(coro):
    return asyncio.run(coro)


def test_set_msg_id_persists_to_db(monkeypatch, fake_redis):
    """После деплоя память пуста — без базы бот присылал новое меню вместо правки."""
    saved = []
    monkeypatch.setattr(models, "set_user_last_msg", lambda uid, mid: saved.append((uid, mid)))
    fsm.reset_memory()

    fsm.set_msg_id(123, "mid-1")

    assert saved == [(123, "mid-1")]


def test_state_restores_mid_from_db(monkeypatch, fake_redis):
    monkeypatch.setattr(models, "get_user_last_msg", lambda uid: "db-mid")
    fsm.reset_memory()

    _, _, mid = fsm.get_state(123)

    assert mid == "db-mid", "бот должен править прежнее сообщение"


def test_db_restore_happens_once(monkeypatch, fake_redis):
    calls = []

    def fake_get(uid):
        calls.append(uid)
        return ""

    monkeypatch.setattr(models, "get_user_last_msg", fake_get)
    fsm.reset_memory()

    fsm.get_state(123)
    fsm.get_state(123)
    fsm.get_state(123)

    assert calls == [123], "запрос в базу не должен повторяться на каждый вызов"


def test_clear_allows_restore_again(monkeypatch, fake_redis):
    calls = []

    def fake_get(uid):
        calls.append(uid)
        return ""

    monkeypatch.setattr(models, "get_user_last_msg", fake_get)
    fsm.reset_memory()

    fsm.get_state(123)
    fsm.clear(123)
    fsm.get_state(123)

    assert calls == [123, 123]


def test_startup_does_not_send_menu(monkeypatch, fake_redis):
    """Перезапуск не должен добавлять второе главное меню."""
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-1"}}}
    fsm.reset_memory()

    _run(bot_module._notify_admin_on_start(api))

    kwargs = api.send_message.await_args.kwargs
    assert kwargs["user_id"] == ADMIN_USER_ID
    assert not kwargs.get("attachments"), "это плашка, а не меню"
