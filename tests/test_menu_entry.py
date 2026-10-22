"""Вход в меню: после очистки чата и перезапуска бота пользователь не без кнопок."""
import asyncio
from unittest.mock import AsyncMock

import bot as bot_module
import handlers.menu as menu
import handlers.router as router
from config import ADMIN_USER_ID
from utils import fsm
from utils.fsm import S


def _run(coro):
    return asyncio.run(coro)


def _api(mid="menu-1"):
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": mid}}}
    api.update_message.return_value = True
    return api


def _labels(api):
    attachments = api.send_message.await_args.kwargs.get("attachments") or []
    for att in attachments:
        if att.get("type") == "inline_keyboard":
            return [b["payload"] for row in att["payload"]["buttons"] for b in row]
    return []


def _patch_roles(monkeypatch, is_admin_user=True):
    monkeypatch.setattr(menu, "is_admin", lambda uid: is_admin_user and uid == ADMIN_USER_ID)
    monkeypatch.setattr(menu, "user_is_moderator", lambda uid: False)


# ==================== Распознавание команд ====================

def test_menu_command_recognised():
    for text in ("/start", "start", "Меню", "  начать ", "старт", "START"):
        assert menu.is_menu_command(text) is True, text


def test_plain_text_is_not_a_command():
    for text in ("", "привет, как дела", "продам слона", "менюшка"):
        assert menu.is_menu_command(text) is False, text


# ==================== Команда и текст вне сценария ====================

def test_start_command_shows_menu_and_resets_flow(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    api = _api()
    uid = ADMIN_USER_ID
    fsm.clear(uid)
    fsm.set_state(uid, S.SELLER_TITLE, title="черновик")

    answered = _run(menu.on_text(uid, api, "/start", S.SELLER_TITLE))

    assert answered is True
    api.send_message.assert_awaited_once()
    assert "admin_open" in _labels(api), "у админа в меню должна быть кнопка админки"
    state, _, msg_id = fsm.get_state(uid)
    assert state == S.IDLE, "сценарий сброшен"
    assert msg_id == "menu-1", "меню запомнено как текущий экран"


def test_idle_text_shows_menu(monkeypatch, fake_redis):
    """После очистки чата любое сообщение должно возвращать меню."""
    _patch_roles(monkeypatch)
    api = _api("menu-2")
    fsm.clear(ADMIN_USER_ID)

    answered = _run(menu.on_text(ADMIN_USER_ID, api, "абракадабра", S.IDLE))

    assert answered is True
    api.send_message.assert_awaited_once()


def test_text_inside_flow_is_not_hijacked(monkeypatch, fake_redis):
    """Внутри сценария бот ждёт данные, а не меню."""
    _patch_roles(monkeypatch)
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    answered = _run(menu.on_text(ADMIN_USER_ID, api, "Велосипед", S.SELLER_TITLE))

    assert answered is False
    api.send_message.assert_not_awaited()


# ==================== Вход по «Начать» ====================

def test_bot_started_greets_with_menu(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    api = _api("menu-3")
    fsm.clear(ADMIN_USER_ID)

    _run(menu.on_bot_started({"user": {"user_id": ADMIN_USER_ID}}, api))

    api.send_message.assert_awaited_once()
    labels = _labels(api)
    assert "admin_open" in labels
    assert "seller_start" in labels and "buyer_start" in labels
    assert fsm.get_state(ADMIN_USER_ID)[2] == "menu-3"


def test_regular_user_menu_has_no_admin_button(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    api = _api("menu-4")

    _run(menu.on_bot_started({"user": {"user_id": 555}}, api))

    labels = _labels(api)
    assert "admin_open" not in labels
    assert "seller_start" in labels


def test_repeated_start_shows_menu_again(monkeypatch, fake_redis):
    """После очистки переписки старое сообщение невидимо, поэтому «Начать» шлёт новое."""
    _patch_roles(monkeypatch)
    api = _api("menu-6")
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "old-screen")

    _run(menu.on_bot_started({"user": {"user_id": ADMIN_USER_ID}}, api))

    api.delete_message.assert_awaited_once_with("old-screen")
    api.send_message.assert_awaited_once()
    assert fsm.get_state(ADMIN_USER_ID)[2] == "menu-6"


# ==================== Перезапуск приложения ====================

def test_startup_replaces_the_previous_menu(monkeypatch, fake_redis):
    """При перезапуске меню приходит, но прежнее удаляется — без дублей."""
    _patch_roles(monkeypatch)
    api = _api("menu-5")
    api.delete_message.return_value = True
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "menu-old")

    _run(bot_module._notify_admin_on_start(api))

    api.send_message.assert_awaited_once()
    assert api.send_message.await_args.kwargs["user_id"] == ADMIN_USER_ID
    assert "admin_open" in _labels(api)
    api.delete_message.assert_awaited_once_with("menu-old")
    assert fsm.get_state(ADMIN_USER_ID)[2] == "menu-5"


# ==================== Роутер: текст вне FSM ====================

def _message(text, user_id=ADMIN_USER_ID):
    return {"sender": {"user_id": user_id}, "body": {"text": text}}


def test_router_command_skips_relay(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    calls = []

    async def fake_relay(message, api):
        calls.append(1)
        return True

    import handlers.relay as relay
    monkeypatch.setattr(relay, "try_relay_seller_reply", fake_relay)
    monkeypatch.setattr(router, "upsert_user", lambda *a, **kw: None)
    api = _api("menu-6")
    fsm.clear(ADMIN_USER_ID)

    _run(router.handle_message(_message("/start"), api))

    assert calls == [], "/start не должен уходить как ответ продавца покупателю"
    api.send_message.assert_awaited_once()


def test_router_idle_text_falls_back_to_menu(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)

    async def fake_relay(message, api):
        return False

    import handlers.relay as relay
    monkeypatch.setattr(relay, "try_relay_seller_reply", fake_relay)
    monkeypatch.setattr(router, "upsert_user", lambda *a, **kw: None)
    api = _api("menu-7")
    fsm.clear(ADMIN_USER_ID)

    _run(router.handle_message(_message("здравствуйте"), api))

    api.send_message.assert_awaited_once()
    assert fsm.get_state(ADMIN_USER_ID)[2] == "menu-7"
