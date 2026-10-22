"""«Поделиться контактом» — опция рядом с обычным вводом контакта."""
import asyncio
from unittest.mock import AsyncMock

import handlers.seller as seller
from keyboards import kb_contact_input
from utils import fsm
from utils.fsm import S

UID = 99001
VCF = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\n"
    "TEL;TYPE=cell:+79991234567\r\nFN:Иван\r\nEND:VCARD\r\n"
)


def _run(coro):
    return asyncio.run(coro)


def _buttons(kb):
    return kb["payload"]["buttons"]


def _contact_message(vcf=VCF):
    return {
        "sender": {"user_id": UID},
        "body": {"text": "", "attachments": [{"type": "contact", "payload": {"vcf_info": vcf}}]},
    }


# ==================== Клавиатура ====================

def test_contact_keyboard_has_share_button_and_back():
    buttons = _buttons(kb_contact_input())
    assert buttons[0][0]["type"] == "request_contact"
    assert "Поделиться контактом" in buttons[0][0]["text"]
    assert buttons[1][0]["payload"] == "back"


# ==================== Разбор контакта ====================

def test_shared_contact_phone_is_extracted():
    assert seller._extract_shared_contact(_contact_message()) == "+79991234567"


def test_shared_contact_keeps_the_plus():
    """В VCF номер приходит без плюса, в объявлении он должен быть +7…"""
    vcf = "BEGIN:VCARD\r\nTEL;TYPE=cell:79991234567\r\nEND:VCARD\r\n"
    assert seller._extract_shared_contact(_contact_message(vcf)) == "+79991234567"


def test_missing_contact_returns_none():
    assert seller._extract_shared_contact({"body": {"text": "привет"}}) is None
    assert seller._extract_shared_contact({"body": {"attachments": [{"type": "photo"}]}}) is None


# ==================== Шаг контакта ====================

def test_shared_contact_moves_flow_to_photos(monkeypatch, fake_redis):
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_CONTACT)

    _run(seller.on_message(_contact_message(), api))

    _, data, _ = fsm.get_state(UID)
    assert data.get("contact_info") == "+79991234567"
    assert fsm.get_state(UID)[0] == S.SELLER_PHOTOS
    assert "фото" in api.update_message.await_args.args[1].lower()


def test_typed_contact_still_works(monkeypatch, fake_redis):
    """Чужой контакт (например, для объявления другого человека) — текстом."""
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_CONTACT)

    _run(seller.on_message({
        "sender": {"user_id": UID}, "body": {"text": "+7 900 111-22-33"},
    }, api))

    _, data, _ = fsm.get_state(UID)
    assert data.get("contact_info") == "+7 900 111-22-33"
    assert fsm.get_state(UID)[0] == S.SELLER_PHOTOS


def test_contact_prompt_explains_both_ways(monkeypatch, fake_redis):
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_DESCRIPTION)

    _run(seller.on_message({"sender": {"user_id": UID}, "body": {"text": "описание"}}, api))

    text = api.update_message.await_args.args[1]
    assert "телефон" in text
    assert "Поделиться контактом" in text
    assert "чужое объявление" in text, "продавец может размещать чужое объявление"
