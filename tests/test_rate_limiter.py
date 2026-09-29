"""Тесты rate limiter на fakeredis."""
from middlewares.rate_limiter import is_rate_limited


def test_under_limit_allowed(fake_redis):
    for _ in range(9):
        assert is_rate_limited(1, "callback", max_requests=10, window_seconds=30) is False


def test_over_limit_blocked(fake_redis):
    for _ in range(10):
        is_rate_limited(1, "callback", max_requests=10, window_seconds=30)
    assert is_rate_limited(1, "callback", max_requests=10, window_seconds=30) is True


def test_different_actions_isolated(fake_redis):
    for _ in range(10):
        is_rate_limited(1, "callback", max_requests=10, window_seconds=30)
    assert is_rate_limited(1, "message", max_requests=10, window_seconds=30) is False


def test_different_users_isolated(fake_redis):
    for _ in range(10):
        is_rate_limited(1, "callback", max_requests=10, window_seconds=30)
    assert is_rate_limited(2, "callback", max_requests=10, window_seconds=30) is False


def test_fail_open_on_redis_error(fake_redis, monkeypatch):
    import middlewares.rate_limiter as rl

    def boom(*a, **k):
        raise ConnectionError("redis down")

    monkeypatch.setattr(rl, "get_redis", boom)
    assert is_rate_limited(1, "callback", max_requests=5, window_seconds=30) is False
