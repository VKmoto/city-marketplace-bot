"""Админ-панель не должна размножаться при повторных нажатиях кнопки."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
from config import ADMIN_USER_ID
from utils import fsm


def _run(coro):
    return asyncio.run(coro)


def _callback(payload: str = "admin_open"):
    return {"payload": payload, "user": {"user_id": ADMIN_USER_ID}}


def _setup(monkeypatch):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)


def test_first_click_sends_panel_and_remembers_it(monkeypatch, fake_redis):
    _setup(monkeypatch)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "panel-1"}}}
    fsm.clear(ADMIN_USER_ID)

    _run(admin.on_callback(_callback(), api))

    api.send_message.assert_awaited_once()
    state = fsm.get_state(ADMIN_USER_ID)
    assert state[2] == "panel-1"                       # текущий экран — панель
    assert state[1]["admin_panel_msg_id"] == "panel-1"  # запомнили панель


def test_second_click_edits_the_same_message(monkeypatch, fake_redis):
    """Главный баг: каждое нажатие отправляло новую панель."""
    _setup(monkeypatch)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "panel-1"}}}
    api.update_message.return_value = True
    fsm.clear(ADMIN_USER_ID)

    _run(admin.on_callback(_callback(), api))   # первая панель
    _run(admin.on_callback(_callback(), api))   # повторное нажатие
    _run(admin.on_callback(_callback(), api))   # и ещё раз

    assert api.send_message.await_count == 1, "панель должна отправляться один раз"
    ids = {c.args[0] for c in api.update_message.await_args_list if c.args}
    assert ids == {"panel-1"}


def test_click_from_another_screen_replaces_panel(monkeypatch, fake_redis):
    """Если пользователь на другом экране — новая панель, а старая удаляется."""
    _setup(monkeypatch)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "panel-2"}}}
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "other-screen")
    fsm.update_data(ADMIN_USER_ID, admin_panel_msg_id="panel-1")

    _run(admin.on_callback(_callback(), api))

    api.send_message.assert_awaited_once()
    api.delete_message.assert_awaited_once_with("panel-1")
    data = fsm.get_state(ADMIN_USER_ID)[1]
    assert data["admin_panel_msg_id"] == "panel-2"


def test_back_to_panel_edits_current_screen(monkeypatch, fake_redis):
    _setup(monkeypatch)
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "panel-1")

    _run(admin.on_callback(_callback("admin_menu"), api))

    api.send_message.assert_not_awaited()
    api.update_message.assert_awaited_once()
    assert api.update_message.await_args.args[0] == "panel-1"


def test_panel_is_not_sent_when_max_returns_no_mid(monkeypatch, fake_redis):
    """Если отправка не удалась, не сохраняем пустой id."""
    _setup(monkeypatch)
    api = AsyncMock()
    api.send_message.return_value = {"error": "http_500"}
    fsm.clear(ADMIN_USER_ID)

    _run(admin.on_callback(_callback(), api))

    assert fsm.get_state(ADMIN_USER_ID)[1].get("admin_panel_msg_id") is None
