"""Общая логика «Redis недоступен — работаем без него».

Redis в проекте не критичен: состояния FSM и счётчики rate-limit можно держать
в памяти процесса. Модули спрашивают `ready()` и при ошибке вызывают
`mark_broken()`: после этого `REDIS_RETRY_AFTER` секунд к Redis не обращаемся,
а работаем в памяти, чтобы не платить таймаутом на каждый апдейт.

Пустой `REDIS_URL` или `memory://` означает «Redis не используем вообще».
"""
import logging
import time

import redis

from config import REDIS_URL

logger = logging.getLogger("bot.redis")

REDIS_RETRY_AFTER = 60
_broken_until = 0.0
_announced = False


def enabled() -> bool:
    """Задан ли Redis вообще (пустой URL или memory:// — только память)."""
    url = (REDIS_URL or "").strip()
    return bool(url) and not url.startswith("memory://")


def ready() -> bool:
    """Можно ли сейчас пытаться обращаться к Redis."""
    return enabled() and time.time() >= _broken_until


def mark_broken(exc: Exception) -> None:
    """Запоминает, что Redis недоступен: работаем в памяти и не долбим его."""
    global _broken_until, _announced
    _broken_until = time.time() + REDIS_RETRY_AFTER
    if not _announced:
        _announced = True
        logger.warning(
            "Redis недоступен (%s) — данные хранятся в памяти процесса. "
            "Бот продолжит работать, но состояния не переживут перезапуск; "
            "повторная попытка через %s с.",
            exc,
            REDIS_RETRY_AFTER,
        )


def reset() -> None:
    """Сбрасывает предохранитель (используется в тестах и при переподключении)."""
    global _broken_until, _announced
    _broken_until = 0.0
    _announced = False


def status(ping) -> str:
    """Строка для лога при старте: чем реально пользуемся."""
    if not enabled():
        return "память процесса (REDIS_URL не задан)"
    try:
        ping()
        return "Redis"
    except (redis.RedisError, OSError) as exc:
        mark_broken(exc)
        return f"память процесса ({exc})"
