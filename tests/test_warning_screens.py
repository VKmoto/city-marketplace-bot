"""Предупреждающие экраны: без кнопок возврата и без дублирования меню."""
import asyncio
from unittest.mock import AsyncMock

import handlers.buyer as buyer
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


def _attachments(api):
    return api.update_message.await_args.kwargs.get("attachments")


# ==================== «Мои объявления» ====================

def test_empty_listings_screen_has_no_buttons(monkeypatch, fake_redis):
    """Кнопка «в меню» здесь рисовала второе сообщение с меню — её нет."""
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [])
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(seller._show_my_listings(ADMIN_USER_ID, api, edit_msg_id="m1"))

    text = api.update_message.await_args.args[1]
    assert "нет объявлений" in text
    assert "Начать" in text, "подсказываем, как вернуться"
    assert _attachments(api) == [], "кнопок быть не должно"


def test_listings_screen_keeps_items_and_exit(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [
        {"listing_id": 7, "title": "Велосипед", "status": "active"},
    ])
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(seller._show_my_listings(ADMIN_USER_ID, api, edit_msg_id="m1"))

    payloads = [
        b["payload"]
        for row in _attachments(api)[0]["payload"]["buttons"] for b in row
    ]
    assert "myedit:7" in payloads
    assert "start_menu" in payloads, "из списка выход в меню нужен"


# ==================== Каталог без городов ====================

def test_catalog_without_cities_has_no_buttons(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "get_active_channels", lambda: [])
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(buyer._render_city_screen(ADMIN_USER_ID, api, "m1"))

    text = api.update_message.await_args.args[1]
    assert "нет активных городов" in text
    assert _attachments(api) == []


# ==================== Панель модератора без каналов ====================

def test_moderator_without_channels_has_no_buttons(monkeypatch, fake_redis):
    monkeypatch.setattr(moderator, "_channels", lambda uid: [])
    api = _api()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "m1")

    _run(moderator.on_callback(
        {"payload": "mod_open", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    text = api.update_message.await_args.args[1]
    assert "нет привязанных каналов" in text
    assert _attachments(api) == []


# ==================== Вход из канала: экран заменяется, а не добавляется ====================

def test_buyer_start_removes_previous_screen(monkeypatch, fake_redis):
    """Раньше состояние сбрасывалось до удаления и меню оставалось в чате."""
    monkeypatch.setattr(buyer, "get_active_channels", lambda: [])
    api = _api("new-1")
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "old-menu")

    _run(buyer.on_callback(
        {"payload": "buyer_start", "user": {"user_id": ADMIN_USER_ID}, "message": None},
        api,
    ))

    api.delete_message.assert_awaited_once_with("old-menu")
    api.send_message.assert_awaited_once()
    assert fsm.get_state(ADMIN_USER_ID)[2] == "new-1"


# ==================== Диагностика в логах ====================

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
