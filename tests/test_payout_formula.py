"""Формула расчёта с владельцем канала и ежемесячная сводка.

Два независимых сюжета, но оба про деньги:
- выплата владельцу = (начисления − налог) × доля владельца, налог опционален;
- 1-го числа админу приходит сводка по поступлениям за прошлый месяц.
"""
import asyncio
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import models
from utils import monthly_report
from utils.payout_text import formula_short, owner_formula_text


def _run(coro):
    return asyncio.run(coro)


# ==================== Формула ====================

def test_breakdown_with_tax():
    """(1000 − 6%) × 50% = 470, комиссия — остаток."""
    b = models.payout_breakdown(1000, 50, 6)

    assert b["accrued"] == Decimal("1000.00")
    assert b["tax"] == Decimal("60.00")
    assert b["base"] == Decimal("940.00")
    assert b["payout"] == Decimal("470.00")
    assert b["commission"] == Decimal("470.00")


def test_breakdown_without_tax():
    b = models.payout_breakdown(1000, 50, 0)

    assert b["tax"] == Decimal("0.00")
    assert b["payout"] == Decimal("500.00")


def test_breakdown_rounds_to_kopecks():
    b = models.payout_breakdown("99.99", 33, 6)

    assert b["payout"] == Decimal("31.02")
    assert b["base"] + b["tax"] == b["accrued"]


def test_breakdown_zero_safe():
    b = models.payout_breakdown(None, 100, 6)

    assert b["payout"] == Decimal("0.00")


def test_tax_percent_is_capped():
    """Случайные 500% не должны превратить налог в грабёж — потолок 50%."""
    saved = []
    original = models.db_cursor

    class Cur:
        def execute(self, sql, params=None):
            saved.append(params)

    class Ctx:
        def __enter__(self):
            return Cur()

        def __exit__(self, *exc):
            return False

    models.db_cursor = lambda: Ctx()
    try:
        models.set_channel_owner_tax(-100, 500)
    finally:
        models.db_cursor = original

    assert saved and saved[0] == (50, -100)


def test_tax_is_recorded_in_payout(monkeypatch):
    """Ставку налога пишем в выплату: через год видно, по какой считали."""
    rows = [{"payment_channel_id": 1, "amount": Decimal("1000")}]
    executed = []

    class Cur:
        def execute(self, sql, params=None):
            executed.append((str(sql), params))

        def fetchall(self):
            return rows

        def fetchone(self):
            return {"payout_id": 1, "channel_id": -100, "amount": Decimal("470.00"),
                    "owner_share_percent": 50, "payments_count": 1,
                    "created_at": None, "tax_percent": 6}

    class Ctx:
        def __enter__(self):
            return Cur()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())
    monkeypatch.setattr(models, "_count_payments", lambda cur, cid: 1)

    payout = models.create_channel_payout(-100, 50, 1, tax_percent=6)

    assert payout["amount"] == Decimal("470.00")
    assert payout["tax_percent"] == 6
    insert_params = next(p for s, p in executed if "INSERT INTO channel_payouts" in s)
    assert insert_params[1] == Decimal("470.00")
    assert insert_params[-1] == 6


def test_owner_explanation_mentions_formula_and_example():
    text = owner_formula_text(50, 6)

    assert "налог 6%" in text
    assert "470" in text, "пример должен считать с налогом"
    assert "официально" in text, "владельцу нужен путь к варианту без удержания"
    assert formula_short(50, 6) == "(начисления − 6%) × 50%"


def test_owner_explanation_without_tax():
    text = owner_formula_text(50, 0)

    assert "налог не удерживается" in text
    assert "500" in text
    assert formula_short(50, 0) == "начисления × 50%"


# ==================== Ежемесячная сводка ====================

def test_previous_month_start_handles_january():
    assert monthly_report._previous_month_start(datetime(2026, 1, 15)) == datetime(2025, 12, 1)
    assert monthly_report._previous_month_start(datetime(2026, 10, 24)) == datetime(2026, 9, 1)


def test_report_text_contains_sections():
    stats = {
        "start": datetime(2026, 9, 1), "end": datetime(2026, 10, 1),
        "total": Decimal("1234"), "count": 5,
        "by_kind": {"promotion": {"total": Decimal("594"), "count": 3}},
        "by_channel": [{"channel_id": -100, "title": "Барахолка",
                        "accrued": Decimal("400")}],
        "payouts_total": Decimal("0"), "payouts_count": 0,
    }

    text = monthly_report.monthly_report_text(stats)

    assert "Сводка за 09.2026" in text
    # fmt_money разделяет разряды неразрывным пробелом
    assert "1\xa0234 ₽" in text or "1 234 ₽" in text
    assert "выделение объявления" in text
    assert "Барахолка: 400 ₽" in text
    assert "Выплат владельцам за месяц не было" in text
    assert "6%" in text
    # Валюта не должна дублироваться
    assert "₽ ₽" not in text


def test_report_is_sent_to_admin(monkeypatch):
    import bot as bot_module

    monkeypatch.setattr(bot_module, "ADMIN_USER_ID", 42)
    stats = {
        "start": datetime(2026, 9, 1), "end": datetime(2026, 10, 1),
        "total": Decimal("100"), "count": 1, "by_kind": {}, "by_channel": [],
        "payouts_total": Decimal("0"), "payouts_count": 0,
    }
    monkeypatch.setattr(monthly_report, "collect_month_stats", lambda: stats)
    api = AsyncMock()

    assert _run(bot_module._send_monthly_report(api)) is True
    assert api.send_message.await_args.kwargs["user_id"] == 42
    assert "Сводка" in api.send_message.await_args.kwargs["text"]


def test_report_skipped_without_admin(monkeypatch):
    import bot as bot_module

    monkeypatch.setattr(bot_module, "ADMIN_USER_ID", 0)

    assert _run(bot_module._send_monthly_report(AsyncMock())) is False


def test_seconds_until_first_day_of_month():
    from utils.db_backup import seconds_until

    now = datetime(2026, 10, 24, 12, 0)
    wait = seconds_until(10, 0, now=now, day=1)

    # с 24 октября до 1 ноября 10:00 — чуть больше 7 суток
    assert 7 * 86400 < wait < 8 * 86400

    early = datetime(2026, 10, 1, 9, 0)
    assert seconds_until(10, 0, now=early, day=1) == 3600


def test_monthly_report_hour_default():
    import bot as bot_module

    assert bot_module.MONTHLY_REPORT_HOUR == 10
    assert bot_module.MONTHLY_REPORT_ENABLED is True
