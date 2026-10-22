"""Кнопки поста: «Хочу купить» (действие) и «Пожаловаться» (ссылка)."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
from config import ADMIN_USER_ID
from keyboards import kb_catalog_listing
from utils import fsm
from utils.common import extract_phone, listing_post_text, phone_text

UID = 94001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.update_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    return api


def _buttons(kb):
    return kb["payload"]["buttons"]


# ==================== Телефон в тексте ====================

def test_phone_with_spaces_and_dashes():
    assert extract_phone("+7 938 404-44-19") == "tel:+79384044419"


def test_phone_without_plus_and_leading_eight():
    assert extract_phone("89384044419") == "tel:+79384044419"
    assert extract_phone("79384044419") == "tel:+79384044419"


def test_phone_text_is_human_readable():
    assert phone_text("+7 938 404-44-19") == "+79384044419"


def test_all_contacts_stay_in_the_text():
    """Кнопки звонка нет, поэтому телефон печатается всегда."""
    listing = {"title": "Велосипед", "price": 100, "contact_info": "+7 938 404-44-19",
               "contact_shared": True}
    assert "+7 938 404-44-19" in listing_post_text(listing)


def test_several_contacts_are_kept():
    listing = {"title": "Велосипед", "price": 100,
               "contact_info": "дом: +7 495 123-45-67\nмоб: +7 938 404-44-19",
               "contact_shared": False}
    text = listing_post_text(listing)
    assert "+7 495 123-45-67" in text and "+7 938 404-44-19" in text


# ==================== Кнопки поста ====================

def test_post_has_want_button_and_report_link():
    kb = admin._listing_post_keyboard({"listing_id": 5}, "https://max.ru/bot?start=report_5")
    rows = _buttons(kb)
    assert rows[0][0]["type"] == "callback"
    assert rows[0][0]["payload"] == "want:5"
    assert "Хочу купить" in rows[0][0]["text"]
    assert rows[1][0]["type"] == "link"
    assert rows[1][0]["url"] == "https://max.ru/bot?start=report_5"


def test_post_keeps_report_usable_without_link():
    kb = admin._listing_post_keyboard({"listing_id": 5})
    rows = _buttons(kb)
    assert rows[1][0]["payload"] == "report:5", "жалоба должна работать и колбэком"


def test_no_tel_or_mailto_links_in_keyboards():
    """В кнопках-ссылках MAX принимает только http/https."""
    for kb in (
        admin._listing_post_keyboard({"listing_id": 5}, "https://max.ru/x"),
        kb_catalog_listing(5, "https://max.ru/x"),
    ):
        urls = [b.get("url", "") for row in _buttons(kb) for b in row]
        assert all(u.startswith("https://") for u in urls if u)


# ==================== Карточка ====================

def test_card_has_want_button():
    rows = _buttons(kb_catalog_listing(7, "https://max.ru/bot?start=report_7"))
    assert rows[0][0]["payload"] == "want:7"
    assert rows[1][0]["url"] == "https://max.ru/bot?start=report_7"
    assert rows[-1][0]["payload"] == "back_to_list"


# ==================== Действие «Хочу купить» ====================

def test_want_notifies_seller_and_buyer(monkeypatch, fake_redis):
    sent = {}

    async def fake_warning(api, uid, text, keyboard=None):
        sent[uid] = text
        return True

    monkeypatch.setattr(buyer.notify, "send_warning", fake_warning)
    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "title": "Велосипед", "status": "active", "seller_id": 777,
    })
    monkeypatch.setattr(buyer, "log_action", lambda *a, **kw: None)
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "want:7", "user": {"user_id": UID}}, api))

    assert "интересуются" in sent[777]
    assert "Велосипед" in sent[777]
    assert "Продавец получил уведомление" in sent[UID]


def test_want_on_own_listing(monkeypatch, fake_redis):
    called = {}

    async def fake_warn(user_id, api, msg_id, warning):
        called["warning"] = warning

    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "title": "Велосипед", "status": "active", "seller_id": UID,
    })
    monkeypatch.setattr(buyer, "_warn_and_menu", fake_warn)
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "want:7", "user": {"user_id": UID}}, api))

    assert "собственное" in called.get("warning", "")


def test_want_on_dead_listing_returns_to_menu(monkeypatch, fake_redis):
    called = {}

    async def fake_warn(user_id, api, msg_id, warning):
        called["warning"] = warning

    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "title": "Велосипед", "status": "sold", "seller_id": 777,
    })
    monkeypatch.setattr(buyer, "_warn_and_menu", fake_warn)
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "want:7", "user": {"user_id": UID}}, api))

    assert "не актуально" in called.get("warning", "")
