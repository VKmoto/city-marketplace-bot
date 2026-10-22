"""Фото объявления и публикация: payload для отправки и видимые ошибки."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.seller as seller
from config import ADMIN_USER_ID
from utils import fsm
from utils.common import photo_token, photos_to_attachments
from utils.fsm import S

UID = 97001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-1"}}}
    api.update_message.return_value = True
    return api


# ==================== Payload фото ====================

def test_flat_token_is_extracted():
    assert photo_token({"token": "abc"}) == {"token": "abc"}


def test_nested_photos_token_is_extracted():
    """MAX присылает вложенную структуру — при отправке нужен только token."""
    payload = {"photos": {"photoId": {"token": "tok-1", "width": 100}}}
    assert photo_token(payload) == {"token": "tok-1"}


def test_url_payload_is_extracted():
    assert photo_token({"url": "https://example.com/a.png"}) == {"url": "https://example.com/a.png"}


def test_unknown_payload_returns_none():
    assert photo_token({}) is None
    assert photo_token({"photo_id": 1}) is None
    assert photo_token("строка") is None


def test_attachments_are_cleaned_before_sending():
    photos = [{"photos": {"p": {"token": "t-9", "width": 640}}}]
    att = photos_to_attachments(photos)[0]
    assert att["payload"] == {"token": "t-9"}, "лишние поля ломали отправку вложения"


# ==================== Шаг фото ====================

def test_photo_step_stores_clean_payload(monkeypatch, fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_PHOTOS, photos=[])

    _run(seller.on_message({
        "sender": {"user_id": UID},
        "body": {"text": "", "attachments": [
            {"type": "image", "payload": {"photos": {"p1": {"token": "tok-7"}}}},
        ]},
    }, api))

    _, data, _ = fsm.get_state(UID)
    assert data["photos"] == [{"token": "tok-7"}]
    assert "1/5" in api.update_message.await_args.args[1]


def test_photo_step_accepts_legacy_photo_type(monkeypatch, fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_PHOTOS, photos=[])

    _run(seller.on_message({
        "sender": {"user_id": UID},
        "body": {"attachments": [{"type": "photo", "payload": {"token": "tok-legacy"}}]},
    }, api))

    assert fsm.get_state(UID)[1]["photos"] == [{"token": "tok-legacy"}]


def test_unknown_photo_payload_is_kept_as_is(monkeypatch, fake_redis):
    """Фото не должно теряться, даже если token лежит под неожиданным ключом."""
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.SELLER_PHOTOS, photos=[])
    weird = {"photo_id": 42, "some": "field"}

    _run(seller.on_message({
        "sender": {"user_id": UID},
        "body": {"attachments": [{"type": "image", "payload": weird}]},
    }, api))

    assert fsm.get_state(UID)[1]["photos"] == [weird]


# ==================== Ошибка публикации видна продавцу ====================

def test_publish_failure_is_reported(monkeypatch, fake_redis):
    """Раньше исключение оставляло продавца без ответа вообще."""
    def boom(**kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(seller, "create_listing", boom)
    monkeypatch.setattr(seller, "is_user_blocked", lambda uid: False)
    monkeypatch.setattr(seller, "can_create_listing", lambda uid: True)
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.update_data(
        UID, selected_cities=[1], title="Велосипед", contact_info="+7",
        price=0, category_id=5,
    )

    _run(seller._publish_listing(UID, api, "m-1"))

    text = api.send_message.await_args.kwargs["text"]
    assert "Не удалось сохранить объявление" in text
    assert fsm.get_state(UID)[0] == S.IDLE


# ==================== Уведомления об отклонении/одобрении эфемерны ====================

def test_rejection_notice_has_no_buttons(fake_redis):
    api = _api()

    _run(admin._notify_seller_rejected(api, {"title": "Велосипед", "seller_id": 5}, "спам"))

    assert api.send_message.await_args.kwargs.get("attachments") is None
    assert "спам" in api.send_message.await_args.kwargs["text"]


def test_approval_notice_has_no_buttons(fake_redis):
    api = _api()

    _run(admin._notify_seller_approved(api, {"title": "Велосипед", "seller_id": 5}))

    assert api.send_message.await_args.kwargs.get("attachments") is None
