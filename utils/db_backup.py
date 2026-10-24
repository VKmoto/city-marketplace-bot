"""Резервная копия базы: ежедневный снимок всех таблиц в JSON.

Почему JSON, а не `pg_dump`: в контейнере Amvera может не быть утилиты pg_dump,
а восстановление при этом всё равно делается через наш код. JSON-снимок читаем
человеком, легко проверяется и не требует бинарных утилит.

Дамп приходит админу в MAX файлом — там же, где он всем и управляет.
"""
import json
import logging
from datetime import date, datetime, time
from decimal import Decimal
from typing import Optional

from database import db_cursor
from utils import timefmt

logger = logging.getLogger("bot.backup")

# Порядок как в схеме: проще читать и восстанавливать.
BACKUP_TABLES = (
    "users",
    "channels",
    "moderators",
    "categories",
    "listings",
    "listing_channels",
    "listing_photos",
    "payments",
    "payment_channels",
    "channel_placement_prices",
    "channel_payouts",
    "dialogs",
    "messages",
    "reports",
    "moderation_mutes",
    "audit_log",
)


def _jsonable(value):
    """Приводит значение из psycopg2 к тому, что понимает JSON."""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<binary {len(bytes(value))} байт>"
    return value


def build_backup() -> tuple[str, bytes, dict]:
    """Собирает снимок базы. Возвращает (имя файла, содержимое, статистику).

    Сессия БД открывается один раз на таблицу, строки читаются целиком: база бота
    маленькая (мегабайты), для больших объёмов понадобится пагинация.
    """
    stamp = timefmt.now()
    snapshot: dict = {
        "meta": {
            "created_at": stamp.isoformat(),
            "timezone": timefmt.tz_label(),
            "format": "city-marketplace-backup/1",
            "restore": (
                "Каждая таблица — массив строк с именами колонок. Восстановление: "
                "INSERT в ту же таблицу; порядок — как в списке tables."
            ),
        },
        "tables": {},
    }
    counts: dict[str, int] = {}
    for table in BACKUP_TABLES:
        try:
            with db_cursor() as cur:
                cur.execute(f"SELECT * FROM {table}")  # имя таблицы из константы выше
                rows = cur.fetchall() or []
        except Exception:
            # Одна сломанная таблица не должна отменять весь бэкап
            logger.exception("Не удалось выгрузить таблицу %s", table)
            snapshot["tables"][table] = []
            counts[table] = 0
            continue
        snapshot["tables"][table] = [
            {key: _jsonable(value) for key, value in dict(row).items()} for row in rows
        ]
        counts[table] = len(rows)

    snapshot["meta"]["rows"] = counts
    filename = f"marketplace-backup-{stamp.strftime('%Y-%m-%d-%H%M')}.json"
    payload = json.dumps(snapshot, ensure_ascii=False, indent=1, default=str).encode("utf-8")
    logger.info(
        "Бэкап собран: %s, %.1f КБ, строк всего %s",
        filename, len(payload) / 1024, sum(counts.values()),
    )
    return filename, payload, counts


def backup_caption(filename: str, payload: bytes, counts: dict) -> str:
    """Короткая подпись к файлу: что внутри и как этим пользоваться."""
    total = sum(counts.values())
    key_tables = ("listings", "users", "channels", "payments")
    lines = [
        "💾 Резервная копия базы",
        f"📅 {timefmt.now().strftime('%d.%m.%Y %H:%M')} ({timefmt.tz_label()})",
        f"📦 {filename} · {len(payload) / 1024:.0f} КБ · строк {total}",
    ]
    detail = ", ".join(f"{name}: {counts.get(name, 0)}" for name in key_tables)
    if detail:
        lines.append(detail)
    lines.append("Файл — JSON со всеми таблицами, храните его вне чата.")
    return "\n".join(lines)


def seconds_until(hour: int, minute: int = 0, now: Optional[datetime] = None,
                  day: Optional[int] = None) -> float:
    """Сколько секунд ждать до ближайшего наступления hour:minute (местное время).

    `day` задаёт число месяца (например, 1 — «первое число каждого месяца»):
    если в этом месяце оно уже прошло, ждём до следующего.
    """
    current = now or timefmt.now()
    target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day is not None:
        target = target.replace(day=day)
        if target <= current:
            year, month = current.year, current.month + 1
            if month == 13:
                year, month = year + 1, 1
            # Первое число есть в любом месяце, поэтому просто следующий месяц
            target = target.replace(year=year, month=month)
    elif target <= current:
        target = target + (datetime(2000, 1, 2) - datetime(2000, 1, 1))
    return max(1.0, (target - current).total_seconds())
