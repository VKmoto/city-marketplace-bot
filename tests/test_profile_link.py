"""Ссылка на профиль MAX: у людей нет ника, но есть max.ru/u/<хеш>."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
from config import ADMIN_USER_ID
from utils import fsm
from utils.common import extract_profile_link

UID = 95001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.update_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    return api


# ==================== Разбор ссылки из контакта ====================

def test_profile_link_is_extracted_from_contact():
    assert extract_profile_link("+79384044419 https://max.ru/u/abc123") == "https://max.ru/u/abc123"
    assert extract_profile_link("пиши: max.ru/u/xyz") == "", "нужна схема http(s)"


def test_profile_link_with_web_host():
    assert extract_profile_link("https://web.max.ru/u/q1") == "https://web.max.ru/u/q1"


def test_profile_link_strips_trailing_punctuation():
    assert extract_profile_link("(https://max.ru/u/q1).") == "https://max.ru/u/q1"


def test_no_link_in_phone_contact():
    assert extract_profile_link("+7 938 404-44-19") == ""
    assert extract_profile_link(None) == ""


# ==================== Кнопка в посте ====================

def test_post_keyboard_uses_profile_link_from_contact():
    listing = {"listing_id": 5, "contact_info": "https://max.ru/u/abc"}
    kb = admin._listing_post_keyboard(listing, "https://max.ru/u/abc")
    buttons = kb["payload"]["buttons"]
    assert buttons[0][0]["type"] == "link"
    assert buttons[0][0]["url"] == "https://max.ru/u/abc"
    assert buttons[1][0]["type"] == "callback", "жалоба остаётся действием"


def test_post_keyboard_without_link_uses_relay():
    listing = {"listing_id": 5, "contact_info": "+7"}
    kb = admin._listing_post_keyboard(listing)
    assert kb["payload"]["buttons"][0][0]["payload"] == "contact:5"


# ==================== Карточка в каталоге ====================

def test_card_shows_profile_link(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "title": "Велосипед", "price": 100, "description": "",
        "contact_info": "https://max.ru/u/abc", "status": "active", "seller_id": 1,
    })
    monkeypatch.setattr(buyer, "get_listing_photos", lambda lid: [])
    monkeypatch.setattr(buyer, "get_user", lambda uid: {"username": "Владимир Сухомлин"})
    api = _api()
    fsm.clear(UID)

    _run(buyer._render_card_screen(UID, api, "m-1", 7))

    text = api.update_message.await_args.args[1]
    assert "https://max.ru/u/abc" in text
