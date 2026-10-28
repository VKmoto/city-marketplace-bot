"""Платный закреп объявления в канале: включение, срок и возврат шапки.

Место в шапке одно на канал, поэтому здесь важно всё: занять его, не дать занять
дважды, а по окончании срока вернуть нашу шапку — иначе в канале навсегда
останется чужое объявление.
"""
import asyncio
from unittest.mock import AsyncMock

import models
import utils.billing as billing


def _run(coro):
    return asyncio.run(coro)


def test_payment_with_pin_kind_pins_the_post(monkeypatch):
    monkeypatch.setattr(models, "distribute_payment_to_channels", lambda payment: [])
    monkeypatch.setattr(models, "get_listing", lambda lid: {"title": "Велосипед"})
    monkeypatch.setattr(models, "get_listing_post_targets", lambda lid: [
        {"channel_id": -100, "message_id": "m-1"},
    ])
    taken = {}

    def take(channel_id, listing_id, message_id, header_mid, days):
        taken.update(channel_id=channel_id, message_id=message_id,
                     header_mid=header_mid, days=days)
        return True

    monkeypatch.setattr(models, "take_channel_pin", take)

    api = AsyncMock()
    api.get_pinned_message.return_value = {"message": {"body": {
        "mid": "h-1", "text": "Добро пожаловать в городскую барахолку!",
    }}}
    api.pin_message.return_value = {"ok": True}

    text = _run(billing.apply_successful_payment(api, {
        "payment_id": 1, "listing_id": 5, "kind": "pin",
        "channel_id": -100, "days": 3,
    }))

    assert "закреплено" in text
    assert taken == {"channel_id": -100, "message_id": "m-1",
                     "header_mid": "h-1", "days": 3}
    assert api.pin_message.await_args.args[:2] == (-100, "m-1")
    assert api.pin_message.await_args.kwargs.get("notify") is True


def test_pin_without_post_does_not_take_the_slot(monkeypatch):
    """Нет поста — закреплять нечего: место не занимаем и зовём админа."""
    monkeypatch.setattr(models, "distribute_payment_to_channels", lambda payment: [])
    monkeypatch.setattr(models, "get_listing", lambda lid: {"title": "Велосипед"})
    monkeypatch.setattr(models, "get_listing_post_targets", lambda lid: [])
    called = []
    monkeypatch.setattr(models, "take_channel_pin",
                        lambda *args: called.append(args) or True)

    api = AsyncMock()
    text = _run(billing.apply_successful_payment(api, {
        "payment_id": 1, "listing_id": 5, "kind": "pin",
        "channel_id": -100, "days": 3,
    }))

    assert "администратор" in text
    assert called == [], "без поста место закрепа не занимаем"
    api.pin_message.assert_not_awaited()


def test_busy_slot_is_reported(monkeypatch):
    """Место заняли, пока шла оплата — закрепить нельзя, нужен возврат."""
    monkeypatch.setattr(models, "distribute_payment_to_channels", lambda payment: [])
    monkeypatch.setattr(models, "get_listing", lambda lid: {"title": "Велосипед"})
    monkeypatch.setattr(models, "get_listing_post_targets", lambda lid: [
        {"channel_id": -100, "message_id": "m-1"},
    ])
    monkeypatch.setattr(models, "take_channel_pin", lambda *args: False)
    monkeypatch.setattr(models, "get_channel_pin",
                        lambda cid: {"until": "2026-11-01"})

    api = AsyncMock()
    api.get_pinned_message.return_value = {}
    text = _run(billing.apply_successful_payment(api, {
        "payment_id": 1, "listing_id": 5, "kind": "pin",
        "channel_id": -100, "days": 3,
    }))

    assert "занято" in text
    api.pin_message.assert_not_awaited()


def test_expired_pin_restores_header(monkeypatch):
    dropped = []
    monkeypatch.setattr(models, "get_expired_pins", lambda: [
        {"channel_id": -100, "listing_id": 5, "message_id": "m-1", "header_mid": "h-1"},
    ])
    monkeypatch.setattr(models, "drop_channel_pin", lambda cid: dropped.append(cid))

    api = AsyncMock()
    api.unpin_message.return_value = {"ok": True}
    api.pin_message.return_value = {"ok": True}

    assert _run(billing.release_expired_pins(api)) == 1
    api.unpin_message.assert_awaited_once_with(-100)
    assert api.pin_message.await_args.args[:2] == (-100, "h-1")
    assert dropped == [-100], "место освобождается"


def test_expired_pin_without_header_publishes_it_again(monkeypatch):
    """Шапку удалили или её mid неизвестен — публикуем новую и крепим."""
    monkeypatch.setattr(models, "get_expired_pins", lambda: [
        {"channel_id": -100, "listing_id": 5, "message_id": "m-1", "header_mid": ""},
    ])
    monkeypatch.setattr(models, "drop_channel_pin", lambda cid: None)
    monkeypatch.setattr(models, "get_channel",
                        lambda cid: {"channel_id": cid, "header_text": None})
    monkeypatch.setattr(models, "set_channel_header_mid", lambda cid, mid: None)

    api = AsyncMock()
    api.unpin_message.return_value = {"ok": True}
    api.get_username.return_value = "se1_bot"
    api.publish_channel_header.return_value = {"message": {"body": {"mid": "new-1"}}}
    api.pin_message.return_value = {"ok": True}

    _run(billing.release_expired_pins(api))

    api.publish_channel_header.assert_awaited_once()
    assert api.pin_message.await_args.args[:2] == (-100, "new-1")


def test_take_channel_pin_refuses_second_time(monkeypatch):
    """Строка на канал одна: второе объявление место не займёт."""
    executed = []

    class Cursor:
        def __init__(self, inserted):
            self.inserted = inserted

        def execute(self, sql, params=None):
            executed.append(sql)

        def fetchone(self):
            return {"channel_id": -100} if self.inserted else None

    class Ctx:
        def __init__(self, cur):
            self.cur = cur

        def __enter__(self):
            return self.cur

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx(Cursor(inserted=True)))
    assert models.take_channel_pin(-100, 5, "m-1", "h-1", 3) is True
    assert "ON CONFLICT" in " ".join(executed)

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx(Cursor(inserted=False)))
    assert models.take_channel_pin(-100, 6, "m-2", "h-1", 3) is False


def test_pins_for_listings_returns_active_only(monkeypatch):
    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append(sql)

        def fetchall(self):
            return [
                {"listing_id": 5, "channel_id": -100, "until": "2026-11-01"},
                {"listing_id": 6, "channel_id": -200, "until": "2026-11-02"},
            ]

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    pins = models.get_pins_for_listings([5, 6])

    assert set(pins) == {5, 6}
    assert "until > NOW()" in executed[0], "истёкшие закрепы не показываем"
