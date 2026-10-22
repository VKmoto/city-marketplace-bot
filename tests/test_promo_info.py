"""Продвижение: информационные ответы — плашки, а не отдельные экраны."""
import asyncio
from unittest.mock import AsyncMock

import handlers.seller as seller
from utils import fsm

UID = 92001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-1"}}}
    api.update_message.return_value = True
    return api


def test_sold_listing_shows_toast_not_screen(monkeypatch, fake_redis):
    """Экран «Поднять можно только актуальное…» с кнопкой «Назад» больше не нужен."""
    monkeypatch.setattr(seller, "PROMOTION_ENABLED", True)
    monkeypatch.setattr(seller, "_own_listing", lambda uid, lid: {
        "listing_id": lid, "seller_id": uid, "status": "sold", "title": "Велосипед",
    })
    api = _api()
    fsm.clear(UID)

    _run(seller._render_promo_durations(UID, api, "m-1", 7))

    api.send_message.assert_awaited_once()
    text = api.send_message.await_args.kwargs["text"]
    assert "актуальное объявление" in text
    assert not api.send_message.await_args.kwargs.get("attachments"), "плашка без кнопок"
    api.update_message.assert_not_awaited(), "живой экран не трогаем"


def test_pending_payment_is_a_toast(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "PROMOTION_ENABLED", True)
    monkeypatch.setattr(seller, "_own_listing", lambda uid, lid: {
        "listing_id": lid, "seller_id": uid, "status": "active", "title": "Велосипед",
    })
    monkeypatch.setattr(seller, "get_pending_payment_for_listing", lambda lid: {
        "days": 3, "amount": 99,
    })
    api = _api()
    fsm.clear(UID)

    _run(seller._render_promo_durations(UID, api, "m-1", 7))

    text = api.send_message.await_args.kwargs["text"]
    assert "Заявка на продвижение уже создана" in text
    assert not api.send_message.await_args.kwargs.get("attachments")


def test_disabled_promotion_is_a_toast(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "PROMOTION_ENABLED", False)
    api = _api()
    fsm.clear(UID)

    _run(seller._render_promo_durations(UID, api, "m-1", 7))

    assert "не подключено" in api.send_message.await_args.kwargs["text"]
