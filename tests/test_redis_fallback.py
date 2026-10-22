"""Тесты резервного режима без Redis: состояния FSM и rate-limit в памяти процесса."""
import redis

import middlewares.rate_limiter as rate_limiter
import utils.fsm as fsm
from utils import redis_guard


def _broken_client():
    raise redis.exceptions.ConnectionError(
        "Error -2 connecting to host:6379. Name or service not known."
    )


def _patch_redis_down(monkeypatch):
    monkeypatch.setattr(fsm, "get_client", _broken_client)
    monkeypatch.setattr(rate_limiter, "get_redis", _broken_client)
    fsm.reset_memory()


# ==================== FSM ====================

def test_fsm_keeps_working_without_redis(monkeypatch):
    """Раньше при недоступном Redis каждый апдейт падал с ConnectionError."""
    _patch_redis_down(monkeypatch)

    fsm.set_state(1, fsm.S.SELLER_TITLE, msg_id="m-1", title="Велосипед")
    state, data, msg_id = fsm.get_state(1)

    assert state == fsm.S.SELLER_TITLE
    assert data["title"] == "Велосипед"
    assert msg_id == "m-1"


def test_unknown_user_starts_idle(monkeypatch):
    _patch_redis_down(monkeypatch)
    assert fsm.get_state(999) == (fsm.S.IDLE, {}, None)


def test_update_data_merges_in_memory(monkeypatch):
    _patch_redis_down(monkeypatch)
    fsm.set_state(2, fsm.S.SELLER_PRICE, price=100)
    fsm.update_data(2, price=200, description="новый")
    state, data, _ = fsm.get_state(2)
    assert state == fsm.S.SELLER_PRICE
    assert data == {"price": 200, "description": "новый"}


def test_set_msg_id_in_memory(monkeypatch):
    _patch_redis_down(monkeypatch)
    fsm.set_state(3, fsm.S.BUYER_CITY)
    fsm.set_msg_id(3, "mid-42")
    assert fsm.get_state(3)[2] == "mid-42"


def test_clear_removes_state(monkeypatch):
    _patch_redis_down(monkeypatch)
    fsm.set_state(4, fsm.S.SELLER_CONTACT, contact="+7")
    fsm.clear(4)
    assert fsm.get_state(4) == (fsm.S.IDLE, {}, None)


def test_states_are_isolated_per_user(monkeypatch):
    _patch_redis_down(monkeypatch)
    fsm.set_state(10, fsm.S.BUYER_CITY, city_channel_id=1)
    fsm.set_state(11, fsm.S.BUYER_SEARCH, search_words=["стол"])
    assert fsm.get_state(10)[1] == {"city_channel_id": 1}
    assert fsm.get_state(11)[1] == {"search_words": ["стол"]}


# ==================== Rate limit ====================

def test_rate_limiter_limits_without_redis(monkeypatch):
    _patch_redis_down(monkeypatch)
    for _ in range(5):
        assert rate_limiter.is_rate_limited(7, "update", max_requests=5, window_seconds=30) is False
    assert rate_limiter.is_rate_limited(7, "update", max_requests=5, window_seconds=30) is True


def test_rate_limiter_windows_are_separate(monkeypatch):
    _patch_redis_down(monkeypatch)
    for _ in range(5):
        rate_limiter.is_rate_limited(8, "update", max_requests=5, window_seconds=30)
    assert rate_limiter.is_rate_limited(8, "other", max_requests=5, window_seconds=30) is False
    assert rate_limiter.is_rate_limited(9, "update", max_requests=5, window_seconds=30) is False


# ==================== Предохранитель ====================

def test_failed_redis_is_not_called_again(monkeypatch):
    """После первого сбоя к Redis не обращаемся REDIS_RETRY_AFTER секунд."""
    calls = []

    def counting_failure():
        calls.append(1)
        raise redis.exceptions.ConnectionError("down")

    fsm.reset_memory()
    monkeypatch.setattr(fsm, "get_client", counting_failure)

    fsm.set_state(20, fsm.S.SELLER_TITLE)
    fsm.set_state(20, fsm.S.SELLER_PRICE)
    fsm.get_state(20)

    assert len(calls) == 1, "повторные обращения к недоступному Redis не нужны"
    assert fsm.get_state(20)[0] == fsm.S.SELLER_PRICE


def test_guard_reset_allows_retry(monkeypatch):
    fsm.reset_memory()
    monkeypatch.setattr(fsm, "get_client", _broken_client)
    fsm.get_state(21)                      # первая ошибка → предохранитель
    assert redis_guard.ready() is False
    redis_guard.reset()
    assert redis_guard.ready() is True


def test_storage_status_reports_redis_when_available():
    assert fsm.storage_status() == "Redis"


def test_storage_status_reports_memory_when_redis_down(monkeypatch):
    monkeypatch.setattr(fsm, "get_client", _broken_client)
    status = fsm.storage_status()
    assert status.startswith("память процесса")


def test_storage_status_without_redis_url(monkeypatch):
    monkeypatch.setattr(redis_guard, "REDIS_URL", "")
    assert redis_guard.enabled() is False
    assert redis_guard.ready() is False
    assert "REDIS_URL не задан" in fsm.storage_status()


def test_config_allows_missing_redis_url():
    """С резервным режимом REDIS_URL можно вообще не задавать."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    env = {
        k: v for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "REDIS_URL", "MAX_BOT_TOKEN",
                     "WEBHOOK_SECRET", "WEBHOOK_URL", "ADMIN_USER_ID")
    }
    env.update({
        "MAX_BOT_TOKEN": "t",
        "DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
        "WEBHOOK_SECRET": "test-secret-123",
        "WEBHOOK_URL": "https://example.com",
        "PYTHONIOENCODING": "utf-8",
    })
    result = subprocess.run(
        [sys.executable, "-c", "import config; print('OK', bool(config.REDIS_URL))"],
        cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK False"
