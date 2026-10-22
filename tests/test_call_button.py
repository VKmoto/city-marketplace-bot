"""Кнопка «Позвонить мне» (tel:) и ссылка-жалоба в посте."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
import handlers.seller as seller
from config import ADMIN_USER_ID
from keyboards import kb_catalog_listing
from utils import fsm
from utils.common import extract_phone, listing_post_text, phone_text
from utils.fsm import S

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


# ==================== Телефон ====================

def test_phone_with_spaces_and_dashes():
    assert extract_phone("+7 938 404-44-19") == "tel:+79384044419"


def test_phone_without_plus_and_leading_eight():
    assert extract_phone("89384044419") == "tel:+79384044419"
    assert extract_phone("79384044419") == "tel:+79384044419"


def test_phone_ten_digits():
    assert extract_phone("9384044419") == "tel:+79384044419"


def test_first_phone_wins_among_several():
    text = "дом: +7 495 123-45-67\nмоб: +7 938 404-44-19"
    assert extract_phone(text) == "tel:+74951234567"


def test_no_phone_means_no_button():
    assert extract_phone("почта: a@b.ru") == ""
    assert extract_phone("https://max.ru/u/abc") == ""
    assert extract_phone("") == ""
    assert extract_phone(None) == ""


def test_phone_text_is_human_readable():
    assert phone_text("+7 938 404-44-19") == "+79384044419"


def test_phone_with_odd_separators_found():
    assert extract_phone("тел. 7 938 404 44 19 доб. 12") == "tel:+79384044419"


# ==================== Телефон только в кнопке ====================

def test_post_text_hides_shared_phone():
    """Номер из «Поделиться контактом» дублировать в тексте не нужно."""
    listing = {"title": "Велосипед", "price": 100, "contact_info": "+79384044419",
               "contact_shared": True}
    text = listing_post_text(listing)
    assert "+79384044419" not in text


def test_post_text_keeps_typed_contact():
    listing = {"title": "Велосипед", "price": 100,
               "contact_info": "+7 938 404-44-19, a@b.ru", "contact_shared": False}
    text = listing_post_text(listing)
    assert "+7 938 404-44-19" in text


def test_shared_contact_marks_the_listing(monkeypatch, fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_CONTACT)

    _run(seller.on_message({
        "sender": {"user_id": UID},
        "body": {"attachments": [{"type": "contact", "payload": {
            "vcf_info": "BEGIN:VCARD\r\nTEL;TYPE=cell:+79991234567\r\nEND:VCARD\r\n"}}]},
    }, api))

    _, data, _ = fsm.get_state(UID)
    assert data.get("contact_shared") is True


def test_typed_contact_is_not_marked_shared(monkeypatch, fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_CONTACT)

    _run(seller.on_message({"sender": {"user_id": UID}, "body": {"text": "+7 938 404-44-19"}}, api))

    _, data, _ = fsm.get_state(UID)
    assert data.get("contact_shared") is False


def test_card_failure_does_not_eat_the_tap(monkeypatch, fake_redis):
    """Если карточка не открылась, пользователь должен увидеть хоть что-то."""
    called = {}

    async def fake_card(*args, **kwargs):
        raise RuntimeError("boom")

    async def fake_warn(user_id, api, msg_id, warning):
        called["warning"] = warning

    monkeypatch.setattr(buyer, "_render_card_screen", fake_card)
    monkeypatch.setattr(buyer, "_warn_and_menu", fake_warn)
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "buyer_card:7", "user": {"user_id": UID}}, api))

    assert "Возвращаю в главное меню" in called.get("warning", "")


# ==================== Кнопки поста ====================

def test_post_has_call_button_and_report_link():
    """tel: MAX не принимает — звонок это действие, жалоба ссылка."""
    kb = admin._listing_post_keyboard(
        {"listing_id": 5}, True, "https://max.ru/bot?start=report_5"
    )
    rows = _buttons(kb)
    assert rows[0][0]["type"] == "callback"
    assert rows[0][0]["payload"] == "call:5"
    assert "Позвонить" in rows[0][0]["text"]
    assert rows[1][0]["type"] == "link"
    assert rows[1][0]["url"] == "https://max.ru/bot?start=report_5"
    assert "Пожаловаться" in rows[1][0]["text"]


def test_post_keyboard_has_no_tel_links():
    """Только http/https: tel: в кнопке-ссылке даёт 400 от MAX."""
    kb = admin._listing_post_keyboard({"listing_id": 5}, True, "https://max.ru/x")
    urls = [b.get("url", "") for row in _buttons(kb) for b in row]
    assert all(u.startswith("https://") for u in urls if u)


def test_post_without_phone_keeps_report_only():
    kb = admin._listing_post_keyboard({"listing_id": 5}, "", "https://max.ru/bot?start=report_5")
    rows = _buttons(kb)
    assert len(rows) == 1
    assert rows[0][0]["url"].endswith("report_5")


def test_post_falls_back_to_relay_when_nothing_known():
    kb = admin._listing_post_keyboard({"listing_id": 5})
    rows = _buttons(kb)
    assert rows[0][0]["payload"] == "contact:5"
    assert rows[1][0]["payload"] == "report:5"


# ==================== Карточка ====================

def test_card_has_call_button():
    kb = kb_catalog_listing(7, True, "https://max.ru/bot?start=report_7")
    rows = _buttons(kb)
    assert rows[0][0]["payload"] == "call:7"
    assert rows[1][0]["url"] == "https://max.ru/bot?start=report_7"
    assert rows[-1][0]["payload"] == "back_to_list", "назад всегда действием"


def test_card_without_phone_has_no_call_button():
    kb = kb_catalog_listing(7, False, "https://max.ru/bot?start=report_7")
    texts = [b["text"] for row in _buttons(kb) for b in row]
    assert not any("Позвонить" in t for t in texts)


def test_card_screen_shows_call_button(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "title": "Велосипед", "price": 100, "description": "",
        "contact_info": "+7 938 404-44-19", "status": "active", "seller_id": 1,
    })
    monkeypatch.setattr(buyer, "get_listing_photos", lambda lid: [])
    api = _api()
    api.get_username.return_value = "city_bot"
    fsm.clear(UID)

    _run(buyer._render_card_screen(UID, api, "m-1", 7))

    kb = api.update_message.await_args.kwargs["attachments"][0]
    assert _buttons(kb)[0][0]["payload"] == "call:7"


def test_call_button_sends_clickable_number(monkeypatch, fake_redis):
    """Нажатие «Позвонить» присылает номер сообщением — MAX делает его кликабельным."""
    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "contact_info": "+7 938 404-44-19",
    })
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "call:7", "user": {"user_id": UID}}, api))

    text = api.send_message.await_args.kwargs["text"]
    assert "+79384044419" in text


def test_call_button_without_phone_returns_to_menu(monkeypatch, fake_redis):
    called = {}

    async def fake_warn(user_id, api, msg_id, warning):
        called["warning"] = warning

    monkeypatch.setattr(buyer, "get_listing", lambda lid: {"listing_id": lid, "contact_info": ""})
    monkeypatch.setattr(buyer, "_warn_and_menu", fake_warn)
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "call:7", "user": {"user_id": UID}}, api))

    assert "нет телефона" in called.get("warning", "")
