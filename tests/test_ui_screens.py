"""UI-правила: один живой экран, сервисные сообщения закрываются, панели с «Назад»."""
import asyncio
from unittest.mock import AsyncMock

import handlers.menu as menu
from config import ADMIN_USER_ID
from keyboards import kb_admin_menu, kb_dismiss, kb_main_menu, kb_moderator_menu
from utils import fsm
from utils.fsm import S


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb):
    """Payload кнопок; кнопки-ссылки хранят url вместо payload."""
    return [b.get("payload") or b.get("url") for row in kb["payload"]["buttons"] for b in row]


def _labels(kb):
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _callback(payload, mid=None, user_id=ADMIN_USER_ID):
    cb = {"payload": payload, "user": {"user_id": user_id}}
    if mid:
        cb["message"] = {"body": {"mid": mid}}
    return cb


# ==================== Клавиатуры ====================

def test_admin_menu_has_back_to_main_menu():
    """Пока панель открыта, должен быть путь назад в меню."""
    assert "start_menu" in _payloads(kb_admin_menu())
    assert any("главное меню" in label.lower() for label in _labels(kb_admin_menu()))


def test_moderator_menu_has_back_to_main_menu():
    assert "start_menu" in _payloads(kb_moderator_menu())


def test_dismiss_keyboard_has_single_button():
    kb = kb_dismiss()
    assert _payloads(kb) == ["dismiss"]
    assert kb["payload"]["buttons"] == [[
        {"type": "callback", "text": "✅  ОК", "payload": "dismiss"}
    ]]


def test_main_menu_has_no_duplicate_rows():
    payloads = _payloads(kb_main_menu(is_admin=True, is_moderator=True))
    assert len(payloads) == len(set(payloads))


# ==================== Закрытие сервисных сообщений ====================

def test_dismiss_deletes_service_message(monkeypatch, fake_redis):
    api = AsyncMock()
    api.delete_message.return_value = True
    fsm.clear(ADMIN_USER_ID)

    _run(menu.on_callback(_callback("dismiss", mid="service-1"), api))

    api.delete_message.assert_awaited_once_with("service-1")


def test_dismiss_never_deletes_the_live_screen(monkeypatch, fake_redis):
    """Удаление живого экрана оставило бы пользователя с пустым чатом."""
    api = AsyncMock()
    api.delete_message.return_value = True
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "service-1")

    _run(menu.on_callback(_callback("dismiss", mid="service-1"), api))

    api.delete_message.assert_not_awaited()
    assert fsm.get_state(ADMIN_USER_ID)[2] == "service-1"


def test_dismiss_keeps_the_live_screen(monkeypatch, fake_redis):
    """Закрытие уведомления не должно ломать текущий экран."""
    api = AsyncMock()
    api.delete_message.return_value = True
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "live-1")

    _run(menu.on_callback(_callback("dismiss", mid="service-2"), api))

    assert fsm.get_state(ADMIN_USER_ID)[2] == "live-1"


def test_dismiss_without_mid_does_nothing(monkeypatch, fake_redis):
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)

    _run(menu.on_callback(_callback("dismiss"), api))

    api.delete_message.assert_not_awaited()


def test_dismiss_hides_buttons_when_delete_fails(monkeypatch, fake_redis):
    api = AsyncMock()
    api.delete_message.return_value = False
    api.update_message.return_value = True
    fsm.clear(ADMIN_USER_ID)

    _run(menu.on_callback(_callback("dismiss", mid="service-3"), api))

    assert api.update_message.await_args.args[0] == "service-3"


# ==================== Возврат в меню из панели ====================

def test_start_menu_resets_flow_and_reuses_message(monkeypatch, fake_redis):
    api = AsyncMock()
    api.update_message.return_value = True
    monkeypatch.setattr(menu, "is_admin", lambda uid: True)
    monkeypatch.setattr(menu, "user_is_moderator", lambda uid: False)
    fsm.clear(ADMIN_USER_ID)
    fsm.set_state(ADMIN_USER_ID, S.SELLER_TITLE, title="черновик")
    fsm.set_msg_id(ADMIN_USER_ID, "live-1")

    _run(menu.on_callback(_callback("start_menu"), api))

    api.send_message.assert_not_awaited()
    assert api.update_message.await_args.args[0] == "live-1"
    state, data, msg_id = fsm.get_state(ADMIN_USER_ID)
    assert state == S.IDLE, "сценарий сброшен"
    assert msg_id == "live-1", "меню осталось в том же сообщении"
    assert data.get("title") is None
