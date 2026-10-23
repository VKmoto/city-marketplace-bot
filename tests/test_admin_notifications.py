"""Уведомления о новой очереди: админ получает их всегда, даже без владельца канала."""
import asyncio
from unittest.mock import AsyncMock

import handlers.seller as seller
from config import ADMIN_USER_ID
from utils import fsm


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "n-1"}}}
    return api


def _payloads(keyboard):
    return [b["payload"] for row in keyboard["payload"]["buttons"] for b in row]


def test_admin_gets_queue_notification(monkeypatch, fake_redis):
    """Админ получает плашку без кнопок: очередь открывается из меню."""
    staff = AsyncMock(return_value=0)
    sent = []

    async def fake_warning(api, uid, text, keyboard=None):
        sent.append((uid, text, keyboard))
        return True

    monkeypatch.setattr(seller.notify, "notify_channel_staff", staff)
    monkeypatch.setattr(seller.notify, "send_warning", fake_warning)
    monkeypatch.setattr(seller.notify, "channel_label", lambda cid: "Тестовый (город)")
    monkeypatch.setattr(seller, "is_muted", lambda uid, cid=None: False)
    fsm.reset_memory()

    _run(seller._notify_moderators(
        _api(), 555, {"title": "Велосипед", "price": 100, "selected_cities": [10]},
    ))

    assert sent and sent[0][0] == ADMIN_USER_ID
    assert "Новое объявление в очереди" in sent[0][1]
    assert sent[0][2] is None, "плашка без клавиатуры"
    # модератору и владельцу тоже без кнопок
    assert staff.await_args.kwargs.get("attachments") is None


def test_seller_is_not_notified_about_own_listing(monkeypatch, fake_redis):
    sent = []

    async def fake_service(api, uid, text, keyboard=None):
        sent.append(uid)
        return True

    monkeypatch.setattr(seller.notify, "notify_channel_staff", AsyncMock(return_value=0))
    monkeypatch.setattr(seller.notify, "send_service", fake_service)
    monkeypatch.setattr(seller.notify, "channel_label", lambda cid: "Город")
    monkeypatch.setattr(seller, "is_muted", lambda uid, cid=None: False)
    fsm.reset_memory()

    _run(seller._notify_moderators(
        _api(), ADMIN_USER_ID,
        {"title": "Велосипед", "price": 100, "selected_cities": [10]},
    ))

    assert sent == [], "админ сам подал объявление — уведомление не нужно"


def test_muted_admin_is_skipped(monkeypatch, fake_redis):
    sent = []

    async def fake_service(api, uid, text, keyboard=None):
        sent.append(uid)
        return True

    monkeypatch.setattr(seller.notify, "notify_channel_staff", AsyncMock(return_value=0))
    monkeypatch.setattr(seller.notify, "send_service", fake_service)
    monkeypatch.setattr(seller.notify, "channel_label", lambda cid: "Город")
    monkeypatch.setattr(seller, "is_muted", lambda uid, cid=None: True)
    fsm.reset_memory()

    _run(seller._notify_moderators(
        _api(), 555, {"title": "Велосипед", "price": 100, "selected_cities": [10]},
    ))

    assert sent == []


def test_admin_learns_about_edits_too(monkeypatch, fake_redis):
    sent = []

    async def fake_warning(api, uid, text, keyboard=None):
        sent.append((uid, text))
        return True

    monkeypatch.setattr(seller, "get_listing_channel_ids", lambda lid: [10])
    monkeypatch.setattr(seller.notify, "notify_channel_staff", AsyncMock(return_value=0))
    monkeypatch.setattr(seller.notify, "send_warning", fake_warning)
    monkeypatch.setattr(seller.notify, "channel_label", lambda cid: "Город")
    monkeypatch.setattr(seller, "is_muted", lambda uid, cid=None: False)
    fsm.reset_memory()

    _run(seller._notify_moderators_about_edit(_api(), 7, "Велосипед"))

    assert sent and sent[0][0] == ADMIN_USER_ID
    assert "изменил объявление" in sent[0][1]
