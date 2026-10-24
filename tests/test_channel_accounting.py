"""Учёт платежей по каналам.

Размещение даёт начисление своему каналу, выделение делится поровну между каналами,
где объявление опубликовано. Выплата закрывает строки разноски, а не платёж целиком —
иначе один владелец «съедал» бы начисление другому.
"""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import models
from utils import billing
from utils.money import split_amount

LISTING_ID = 5


def _run(coro):
    return asyncio.run(coro)


class _FakeCursor:
    """Курсор-заглушка: собирает вызовы и отдаёт заранее заданные результаты."""

    def __init__(self, calls, results):
        self.calls = calls
        self.results = list(results)

    def execute(self, sql, params=None):
        self.calls.append((" ".join(str(sql).split()), params))

    def fetchone(self):
        return self.results.pop(0) if self.results else None

    def fetchall(self):
        return self.results.pop(0) if self.results else []


class _FakeCtx:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *exc):
        return False


def _fake_db(monkeypatch, calls, results=None):
    cur = _FakeCursor(calls, results or [])
    monkeypatch.setattr(models, "db_cursor", lambda: _FakeCtx(cur))
    return cur


# ==================== Деление суммы ====================

def test_split_keeps_the_total():
    shares = split_amount(Decimal("99"), 2)
    assert shares == [Decimal("49.50"), Decimal("49.50")]


def test_split_gives_remainder_to_last_part():
    shares = split_amount(Decimal("100"), 3)
    assert sum(shares) == Decimal("100.00")
    assert shares[:2] == [Decimal("33.33"), Decimal("33.33")]
    assert shares[2] == Decimal("33.34")


def test_split_without_channels_returns_nothing():
    assert split_amount(Decimal("99"), 0) == []


# ==================== Разноска платежей ====================

def test_placement_credits_its_own_channel(monkeypatch):
    calls = []
    _fake_db(monkeypatch, calls, [{"payment_channel_id": 1, "channel_id": -100,
                                   "amount": Decimal("200")}])

    models.distribute_payment_to_channels({
        "payment_id": 7, "listing_id": LISTING_ID, "amount": Decimal("200"),
        "kind": "placement", "channel_id": -100,
    })

    inserts = [c for c in calls if c[0].startswith("INSERT INTO payment_channels")]
    assert len(inserts) == 1
    assert inserts[0][1][1] == -100, "размещение целиком идёт в свой канал"


def test_promotion_is_split_between_published_channels(monkeypatch):
    calls = []
    _fake_db(monkeypatch, calls, [None, None])
    monkeypatch.setattr(models, "get_published_channel_ids", lambda lid: [-100, -200])

    models.distribute_payment_to_channels({
        "payment_id": 8, "listing_id": LISTING_ID, "amount": Decimal("99"),
        "kind": "promotion", "channel_id": None,
    })

    inserts = [c for c in calls if c[0].startswith("INSERT INTO payment_channels")]
    assert [c[1][1] for c in inserts] == [-100, -200]
    assert [c[1][2] for c in inserts] == [Decimal("49.50"), Decimal("49.50")]


def test_promotion_without_published_channels_is_not_credited(monkeypatch):
    calls = []
    _fake_db(monkeypatch, calls)
    monkeypatch.setattr(models, "get_published_channel_ids", lambda lid: [])

    created = models.distribute_payment_to_channels({
        "payment_id": 9, "listing_id": LISTING_ID, "amount": Decimal("99"),
        "kind": "promotion", "channel_id": None,
    })

    assert created == []
    assert not [c for c in calls if c[0].startswith("INSERT INTO payment_channels")]


def test_distribution_is_idempotent(monkeypatch):
    """Повторное подтверждение оплаты не должно удваивать начисления."""
    calls = []
    _fake_db(monkeypatch, calls, [None, None])
    monkeypatch.setattr(models, "get_published_channel_ids", lambda lid: [-100])

    created = models.distribute_payment_to_channels({
        "payment_id": 10, "listing_id": LISTING_ID, "amount": Decimal("99"),
        "kind": "promotion", "channel_id": None,
    })

    assert created == []
    assert "ON CONFLICT" in calls[-1][0]


# ==================== Выплата закрывает строки разноски ====================

def test_payout_marks_payment_channels_not_payments(monkeypatch):
    calls = []
    _fake_db(monkeypatch, calls, [
        [{"payment_channel_id": 1, "amount": Decimal("120")},
         {"payment_channel_id": 2, "amount": Decimal("80")}],
        {"cnt": 2},
        {"payout_id": 5, "channel_id": -100, "amount": Decimal("160"),
         "owner_share_percent": 80, "payments_count": 2, "created_at": None},
    ])

    payout = models.create_channel_payout(-100, 80, 1, tax_percent=0)

    assert payout["gross"] == Decimal("200"), "вся сумма начислений"
    assert payout["amount"] == Decimal("160.00"), "80% владельцу"
    updates = [c[0] for c in calls if c[0].startswith("UPDATE ")]
    assert updates and updates[0].startswith("UPDATE payment_channels")
    assert not [u for u in updates if u.startswith("UPDATE payments")]


def test_payout_without_payments_returns_none(monkeypatch):
    calls = []
    _fake_db(monkeypatch, calls, [[]])

    assert models.create_channel_payout(-100, 80, 1) is None


# ==================== Оплата разносится при подтверждении ====================

def test_successful_payment_is_distributed_before_service(monkeypatch):
    """Начисление не должно потеряться, даже если включение услуги упадёт."""
    distributed = []
    monkeypatch.setattr(models, "distribute_payment_to_channels",
                        lambda payment: distributed.append(payment["payment_id"]))
    monkeypatch.setattr(models, "get_listing", lambda lid: {"title": "Велосипед"})
    monkeypatch.setattr(models, "activate_promotion", lambda lid, days: None)
    monkeypatch.setattr("handlers.seller._sync_channel_posts", AsyncMock(return_value=1))

    _run(billing.apply_successful_payment(AsyncMock(), {
        "payment_id": 11, "listing_id": LISTING_ID, "amount": Decimal("99"),
        "days": 7, "kind": "promotion", "channel_id": None,
    }))

    assert distributed == [11]
