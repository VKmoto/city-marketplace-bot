"""Предупреждающие экраны показывают меню в том же сообщении — без кнопки «в меню»."""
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


def _payloads(api):
    kb = api.update_message.await_args.kwargs["attachments"][0]
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


def _patch_roles(monkeypatch):
    monkeypatch.setattr(menu, "is_admin", lambda uid: True)
    monkeypatch.setattr(menu, "user_is_moderator", lambda uid: False)


# ==================== Мои объявления ====================

def test_empty_listings_show_menu_instead_of_back_button(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [])
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(seller._show_my_listings(ADMIN_USER_ID, api, edit_msg_id="m1"))

    text = api.update_message.await_args.args[1]
    assert "нет объявлений" in text
    payloads = _payloads(api)
    assert "start_menu" not in payloads, "отдельной кнопки возврата быть не должно"
    assert "admin_open" in payloads, "меню рисуется в том же сообщении"
    assert "seller_start" in payloads


def test_listings_screen_keeps_items_and_menu_exit(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [
        {"listing_id": 7, "title": "Велосипед", "status": "active"},
    ])
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(seller._show_my_listings(ADMIN_USER_ID, api, edit_msg_id="m1"))

    payloads = _payloads(api)
    assert "myedit:7" in payloads
    assert "start_menu" in payloads, "из списка выход в меню нужен"


# ==================== Каталог без городов ====================

def test_catalog_without_cities_shows_menu(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(buyer, "get_active_channels", lambda: [])
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(buyer._render_city_screen(ADMIN_USER_ID, api, "m1"))

    text = api.update_message.await_args.args[1]
    assert "нет активных городов" in text
    payloads = _payloads(api)
    assert "seller_start" in payloads
    assert "start_menu" not in payloads


# ==================== Панель модератора без каналов ====================

def test_moderator_without_channels_shows_menu(monkeypatch, fake_redis):
    _patch_roles(monkeypatch)
    monkeypatch.setattr(moderator, "_channels", lambda uid: [])
    api = _api()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "m1")

    _run(moderator.on_callback(
        {"payload": "mod_open", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    text = api.update_message.await_args.args[1]
    assert "нет привязанных каналов" in text
    assert "admin_open" in _payloads(api)


# ==================== Диагностика в логах ====================

def test_render_warns_when_edit_fails(caplog):
    api = _api()
    api.update_message.return_value = False  # MAX отказал в правке
    fsm.clear(ADMIN_USER_ID)

    with caplog.at_level("WARNING"):
        _run(render(ADMIN_USER_ID, api, "old-1", "текст"))

    api.send_message.assert_awaited_once()
    assert "Не удалось обновить экран" in caplog.text


def test_replace_screen_warns_when_no_mid(caplog):
    api = _api()
    api.send_message.return_value = {"success": True}  # мида нет
    fsm.clear(ADMIN_USER_ID)

    with caplog.at_level("WARNING"):
        _run(replace_screen(ADMIN_USER_ID, api, "текст"))

    assert "не вернул mid" in caplog.text
