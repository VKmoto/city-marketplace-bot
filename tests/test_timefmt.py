"""Московское время в сообщениях: в БД UTC, пользователю — местное."""
from datetime import datetime, timedelta, timezone

import utils.notify as notify
from utils import timefmt


# ==================== Перевод времени ====================

def test_naive_time_is_treated_as_utc():
    """PostgreSQL в контейнере пишет время по UTC без зоны."""
    assert timefmt.fmt(datetime(2026, 10, 22, 7, 5)) == "22.10 10:05"


def test_aware_time_is_converted():
    aware = datetime(2026, 10, 22, 7, 5, tzinfo=timezone.utc)
    assert timefmt.fmt(aware) == "22.10 10:05"


def test_input_value_is_not_mutated():
    value = datetime(2026, 10, 21, 23, 30)
    timefmt.to_local(value)
    assert value.tzinfo is None, "исходный datetime остаётся без зоны"


def test_midnight_rollover():
    """21:30 UTC — это уже следующий день по Москве."""
    assert timefmt.fmt(datetime(2026, 10, 21, 22, 30)) == "22.10 01:30"


def test_none_and_non_datetime_are_safe():
    assert timefmt.fmt(None) == ""
    assert timefmt.fmt("не время") == "не время"


def test_custom_format():
    assert timefmt.fmt(datetime(2026, 10, 22, 7, 5), "%d.%m.%Y %H:%M") == "22.10.2026 10:05"


def test_timezone_name_and_offset():
    assert timefmt.tz_label() in ("Europe/Moscow", "MSK")
    assert timefmt.now().utcoffset() == timedelta(hours=3)


# ==================== Где показывается время ====================

def test_mute_status_uses_local_time(monkeypatch):
    monkeypatch.setattr(
        notify, "get_mute_until", lambda uid, ch=None: datetime(2026, 10, 22, 7, 5)
    )
    assert "10:05" in notify.mute_status_text(42)


def test_mute_status_without_mute(monkeypatch):
    monkeypatch.setattr(notify, "get_mute_until", lambda uid, ch=None: None)
    assert notify.mute_status_text(42) == "🔔 Уведомления включены."
