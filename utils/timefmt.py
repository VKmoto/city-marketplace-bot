"""Показ времени пользователю в московском (или заданном) часовом поясе.

В контейнере Amvera время UTC: PostgreSQL пишет `created_at` по UTC, и psycopg2
возвращает «наивные» datetime без зоны. Пользователю же нужно местное время,
поэтому все временные метки проходят через этот модуль.

Часовой пояс задаётся переменной `TIMEZONE` (по умолчанию `Europe/Moscow`).
Если в образе нет базы tzdata (`zoneinfo` не находит зону), используется
фиксированное смещение UTC+3 — для Москвы оно постоянно с 2014 года.
"""
import logging
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Optional

from config import TIMEZONE

logger = logging.getLogger("bot.timefmt")

DISPLAY_FORMAT = "%d.%m %H:%M"


def _load_tz(name: str) -> tzinfo:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # нет tzdata или неизвестное имя
        logger.warning(
            "Часовой пояс %s недоступен, использую фиксированное смещение UTC+3", name
        )
        return timezone(timedelta(hours=3), "MSK")


TZ_NAME = TIMEZONE
LOCAL_TZ = _load_tz(TZ_NAME)


def to_local(value: Optional[datetime]) -> Optional[datetime]:
    """Переводит время в местное. «Наивное» время считается UTC — так его пишет БД."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(LOCAL_TZ)


def fmt(value: Any, fmt: str = DISPLAY_FORMAT) -> str:
    """Форматирует время для пользователя.

    Значения не-время (например, строка из БД) возвращаются как есть, чтобы
    форматирование не роняло обработчик.
    """
    if value is None:
        return ""
    if not hasattr(value, "strftime"):
        return str(value)
    local = to_local(value)
    return local.strftime(fmt) if local else str(value)


def now() -> datetime:
    """Текущее местное время (с зоной)."""
    return datetime.now(LOCAL_TZ)


def tz_label() -> str:
    """Короткая подпись пояса для сообщений (например, MSK)."""
    return getattr(LOCAL_TZ, "key", None) or (LOCAL_TZ.tzname(None) or "MSK")
