"""Фикстуры: env-переменные до импорта config, fakeredis вместо реального Redis."""
import os
import sys
from pathlib import Path

# Корень проекта в sys.path (тесты лежат в tests/)
ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# env до первого импорта config.py
os.environ.setdefault("MAX_BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/testdb")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("WEBHOOK_SECRET", "test-secret-123")
os.environ.setdefault("WEBHOOK_URL", "https://example.com")
os.environ.setdefault("ADMIN_USER_ID", "1000000001")

import fakeredis  # noqa: E402
import middlewares.rate_limiter as rate_limiter  # noqa: E402
import utils.fsm as fsm  # noqa: E402
import utils.miniapp as miniapp_store  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    """Подменяет Redis-клиентов в fsm, rate_limiter и ключах попыток на fakeredis."""
    # между тестами чистим резервное хранилище в памяти и предохранитель Redis
    fsm.reset_memory()
    rate_limiter.reset_memory()
    miniapp_store.reset_attempts()
    client = fakeredis.FakeStrictRedis(decode_responses=True)
    monkeypatch.setattr(fsm, "get_client", lambda: client)
    monkeypatch.setattr(rate_limiter, "get_redis", lambda: client)
    monkeypatch.setattr(miniapp_store, "get_client", lambda: client)
    yield client
    client.flushall()


@pytest.fixture(autouse=True)
def consent_granted(monkeypatch):
    """По умолчанию согласие считается полученным.

    Почти все тесты проверяют сценарии, а не первый экран; без этой подмены они
    упирались бы в него (проверка согласия ходит в БД и падает без неё).
    Сами правила согласия проверяются в `tests/test_legal.py`, где тесты заново
    подменяют `has_full_consent` — их подмена ставится позже и побеждает.
    """
    import handlers.menu as menu_module

    monkeypatch.setattr(menu_module, "has_full_consent", lambda user_id, version: True)
    yield
