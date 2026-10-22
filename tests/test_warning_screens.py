"""Предупреждения — плашкой без кнопок; действия — в меню с кнопками."""
import asyncio
from unittest.mock import AsyncMock

import handlers.buyer as buyer
import handlers.menu as menu
import handlers.moderator as moderator
import handlers.seller as seller
from config import ADMIN_USER_ID
from utils import fsm
from utils.common import render, replace_screen


def _run(coro):
    return asyncio.run(coro)


def _api(mid="m1"):
    api = AsyncMock()
    api.update_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": mid}}}
    api.delete_message.return_value = True
    return api


def _patch_roles(monkeypatch):
    monkeypatch.setattr(menu, "is_admin", lambda uid: True)
    monkeypatch.setattr(menu, "user_is_moderator", lambda uid: False)


def _warning_attachments(api):
    """Вложения предупреждения: их не должно быть вовсе."""
    return api.send_message.await_args.kwargs.get("attachments")


def _action_payloads(api):
    kb = api.update_message.await_args.kwargs["attachments"][0]
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


# ==================== «Мои объявления» без объявлений ====================

def test_empty_listings_warn_without_buttons_and_keep_menu(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [])
    api = _api("warn-1")
    fsm.clear(ADMIN_USER_ID)

    _run(seller._show_my_listings(ADMIN_USER_ID, api, edit_msg_id="m1"))

    # предупреждение — отдельное сообщение без кнопок
    warning_text = api.send_message.await_args.kwargs["text"]
    assert "нет объявлений" in warning_text
    assert _warning_attachments(api) is None

    # живой экран — меню с кнопками
    payloads = _action_payloads(api)
    assert "seller_start" in payloads and "admin_open" in payloads
    assert fsm.pop_service_msgs(ADMIN_USER_ID) == ["warn-1"]


def test_warning_disappears_on_next_button(monkeypatch, fake_redis):
    """Эфемерность: плашка удаляется при следующем нажатии любой кнопки."""
    _patch_roles(monkeypatch)
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [])
    api = _api("warn-2")
    fsm.clear(ADMIN_USER_ID)
    _run(seller._show_my_listings(ADMIN_USER_ID, api, edit_msg_id="m1"))

    _run(menu.cleanup_service_messages(api, ADMIN_USER_ID))

    api.delete_message.assert_awaited_with("warn-2")


def test_listings_screen_keeps_items_and_exit(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [
        {"listing_id": 7, "title": "Велосипед", "status": "active"},
    ])
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(seller._show_my_listings(ADMIN_USER_ID, api, edit_msg_id="m1"))

    assert "myedit:7" in _action_payloads(api)
    api.send_message.assert_not_awaited(), "список — это экран, без плашки"


# ==================== Каталог без городов ====================

def test_catalog_without_cities_warns_and_keeps_menu(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(buyer, "get_active_channels", lambda: [])
    api = _api("warn-3")
    fsm.clear(ADMIN_USER_ID)

    _run(buyer._render_city_screen(ADMIN_USER_ID, api, "m1"))

    assert "нет активных городов" in api.send_message.await_args.kwargs["text"]
    assert _warning_attachments(api) is None
    assert "seller_start" in _action_payloads(api)


# ==================== Панель модератора без каналов ====================

def test_moderator_without_channels_warns_and_keeps_menu(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(moderator, "_channels", lambda uid: [])
    api = _api("warn-4")
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "m1")

    _run(moderator.on_callback(
        {"payload": "mod_open", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    assert "нет привязанных каналов" in api.send_message.await_args.kwargs["text"]
    assert _warning_attachments(api) is None
    assert "admin_open" in _action_payloads(api)


# ==================== Вход из канала: экран заменяется, а не добавляется ====================

def test_buyer_start_removes_previous_screen(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(buyer, "get_active_channels", lambda: [])
    api = _api("new-1")
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "old-menu")

    _run(buyer.on_callback(
        {"payload": "buyer_start", "user": {"user_id": ADMIN_USER_ID}, "message": None},
        api,
    ))

    api.delete_message.assert_any_await("old-menu")
    assert fsm.get_state(ADMIN_USER_ID)[2] == "new-1"


# ==================== Диагностика ====================

def test_render_warns_when_edit_fails(caplog):
    api = _api()
    api.update_message.return_value = False
    fsm.clear(ADMIN_USER_ID)

    with caplog.at_level("WARNING"):
        _run(render(ADMIN_USER_ID, api, "old-1", "текст"))

    api.send_message.assert_awaited_once()
    assert "Не удалось обновить экран" in caplog.text


def test_replace_screen_warns_when_no_mid(caplog):
    api = _api()
    api.send_message.return_value = {"success": True}
    fsm.clear(ADMIN_USER_ID)

    with caplog.at_level("WARNING"):
        _run(replace_screen(ADMIN_USER_ID, api, "текст"))

    assert "не вернул mid" in caplog.text
