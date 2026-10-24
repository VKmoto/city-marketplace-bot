"""Тесты валидации формата DATABASE_URL/REDIS_URL на старте приложения."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_ENV = {
    "MAX_BOT_TOKEN": "test-token",
    "WEBHOOK_SECRET": "test-secret-123",
    "WEBHOOK_URL": "https://example.com",
    "ADMIN_USER_ID": "1000000001",
}


def _run_config(env_extra: dict) -> subprocess.CompletedProcess:
    """Импортирует config.py в чистом интерпретаторе с заданными env."""
    import os

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "REDIS_URL", "MAX_BOT_TOKEN", "WEBHOOK_SECRET", "WEBHOOK_URL", "ADMIN_USER_ID")
    }
    env.update(REQUIRED_ENV)
    env.update(env_extra)
    env["PYTHONIOENCODING"] = "utf-8"
    code = "import config; print('OK')"
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def test_valid_dsn_pass():
    p = _run_config(
        {
            "DATABASE_URL": "postgresql://user:pass@amvera-u-cnpg-proj-rw:5432/db",
            "REDIS_URL": "redis://:pass@amvera-u-run-proj:6379/0",
        }
    )
    assert p.returncode == 0, p.stderr
    assert "OK" in p.stdout


def test_bare_pg_host_fails_with_hint():
    """Голое имя хоста CNPG-аддона без схемы — понятная ошибка вместо падения пула."""
    p = _run_config(
        {
            "DATABASE_URL": "amvera-vkmoto-cnpg-city-marketplace-bot-rw",
            "REDIS_URL": "redis://localhost:6379/0",
        }
    )
    assert p.returncode != 0
    err = p.stderr
    assert "DATABASE_URL" in err
    assert "postgresql://" in err
    # Подсказка должна содержать пример полного DSN
    assert "5432" in err


def test_redis_without_scheme_fails_with_hint():
    """Голое имя хоста Redis-аддона — понятная ошибка."""
    p = _run_config(
        {
            "DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
            "REDIS_URL": "amvera-vkmoto-run-city-marketplace-bot1",
        }
    )
    assert p.returncode != 0
    err = p.stderr
    assert "REDIS_URL" in err
    assert "redis://" in err


def test_pg_without_host_fails():
    p = _run_config(
        {
            "DATABASE_URL": "postgresql://",
            "REDIS_URL": "redis://localhost:6379/0",
        }
    )
    assert p.returncode != 0
    assert "не содержит хоста" in p.stderr
