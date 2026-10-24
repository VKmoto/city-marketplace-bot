"""Тупик после жалобы: вместо нерабочей «Назад» — выход в меню.

С живого теста: после отправки жалобы экран показывал «⬅️ Назад», который ничего не
делал (возвращаться некуда — жалоба уже ушла, а сценария за спиной нет).
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.buyer as buyer
from utils import fsm

UID = 606
LISTING = 12


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb) -> list[str]:
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


def _labels(kb) -> list[str]:
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _env(monkeypatch):
    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "title": "Велосипед", "status": "active",
        "seller_id": 99, "is_promoted": False,
    })
    monkeypatch.setattr(buyer, "create_report", lambda *a, **k: {"report_id": 1})
    monkeypatch.setattr(buyer, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(buyer, "_autopause_if_needed", AsyncMock())


def test_reported_screen_offers_menu(monkeypatch, fake_redis):
    _env(monkeypatch)
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(buyer.on_callback(
        {"payload": f"reportr:{LISTING}:spam", "user": {"user_id": UID}}, api
    ))

    keyboard = api.update_message.await_args.kwargs["attachments"][0]
    assert _payloads(keyboard) == ["start_menu"], "нужна рабочая кнопка выхода"
    assert _labels(keyboard) == ["🏠 В меню"]
    text = api.update_message.await_args.args[1]
    assert "Жалоба отправлена" in text


def test_duplicate_report_screen_offers_menu(monkeypatch, fake_redis):
    """Повторная жалоба тоже упиралась в нерабочую «Назад»."""
    _env(monkeypatch)
    monkeypatch.setattr(buyer, "create_report", lambda *a, **k: None)
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-2")

    _run(buyer.on_callback(
        {"payload": f"reportr:{LISTING}:spam", "user": {"user_id": UID}}, api
    ))

    keyboard = api.update_message.await_args.kwargs["attachments"][0]
    assert _payloads(keyboard) == ["start_menu"]
    assert _labels(keyboard) == ["🏠 В меню"]
    assert "уже жаловался" in api.update_message.await_args.args[1]
