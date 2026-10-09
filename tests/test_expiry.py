"""Тесты предупреждения продавца о скором снятии объявления."""
import asyncio
from unittest.mock import AsyncMock

import models
import bot


def _run(coro):
    return asyncio.run(coro)


def _listing(listing_id=1, seller_id=500, title="Велосипед", days_left=3):
    return {
        "listing_id": listing_id,
        "seller_id": seller_id,
        "title": title,
        "days_left": days_left,
    }


def test_warns_and_marks_every_listing(monkeypatch):
    monkeypatch.setattr(models, "get_listings_expiring_soon",
                        lambda days: [_listing(1), _listing(2, title="Самокат")])
    marked = []
    monkeypatch.setattr(models, "mark_expiry_warned", lambda lid: marked.append(lid))
    api = AsyncMock()

    warned = _run(bot._warn_about_expiring(api))

    assert warned == 2
    assert marked == [1, 2]
    assert api.send_message.await_count == 2


def test_message_mentions_remaining_days(monkeypatch):
    monkeypatch.setattr(models, "get_listings_expiring_soon", lambda days: [_listing(days_left=3)])
    monkeypatch.setattr(models, "mark_expiry_warned", lambda lid: None)
    api = AsyncMock()

    _run(bot._warn_about_expiring(api))

    text = api.send_message.await_args.kwargs["text"]
    assert "Велосипед" in text
    assert "через 3 дн." in text


def test_last_day_says_today(monkeypatch):
    monkeypatch.setattr(models, "get_listings_expiring_soon", lambda days: [_listing(days_left=0)])
    monkeypatch.setattr(models, "mark_expiry_warned", lambda lid: None)
    api = AsyncMock()

    _run(bot._warn_about_expiring(api))

    assert "сегодня" in api.send_message.await_args.kwargs["text"]


def test_failed_send_is_not_marked(monkeypatch):
    """Если сообщение не ушло — не помечаем, чтобы попробовать в следующий прогон."""
    monkeypatch.setattr(models, "get_listings_expiring_soon",
                        lambda days: [_listing(1), _listing(2, title="Самокат")])
    marked = []
    monkeypatch.setattr(models, "mark_expiry_warned", lambda lid: marked.append(lid))
    api = AsyncMock()

    async def flaky(user_id=None, **kwargs):
        if kwargs.get("text") and "Самокат" in kwargs["text"]:
            raise RuntimeError("MAX недоступен")
        return {"ok": True}

    api.send_message = AsyncMock(side_effect=flaky)

    warned = _run(bot._warn_about_expiring(api))

    assert warned == 1
    assert marked == [1]


def test_nothing_to_warn(monkeypatch):
    monkeypatch.setattr(models, "get_listings_expiring_soon", lambda days: [])
    api = AsyncMock()

    assert _run(bot._warn_about_expiring(api)) == 0
    api.send_message.assert_not_awaited()
