"""Проверки схемы БД.

Тест появился после реального сбоя на Amvera: индекс `idx_listings_promoted`
ссылался на колонку `promoted_until`, которую на существующей базе добавляет только
миграция `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`. Но `CREATE INDEX` выполнялся
внутри `SCHEMA_SQL` — раньше миграции, — и падал:

    psycopg2.errors.UndefinedColumn: column "promoted_until" does not exist

Правило: если колонка добавляется миграцией, индекс по ней создаётся только после
миграции. Здесь это правило проверяется статически, без живой базы.
"""
import inspect
import re

import database
from database import SCHEMA_SQL

TABLE_RE = re.compile(r"CREATE TABLE IF NOT EXISTS\s+(\w+)\s*\((.*?)\n\);", re.S | re.I)
INDEX_RE = re.compile(
    r"CREATE (?:UNIQUE )?INDEX IF NOT EXISTS\s+(\w+)\s+ON\s+(\w+)\s*\(([^)]*)\)", re.I
)
MIGRATED_COLUMN_RE = re.compile(r"ADD COLUMN IF NOT EXISTS\s+(\w+)", re.I)
MIGRATED_PAIR_RE = re.compile(
    r"ALTER TABLE\s+(\w+)\s+ADD COLUMN IF NOT EXISTS\s+(\w+)", re.I
)


def _schema_indexes() -> list[tuple[str, str, list[str]]]:
    """Индексы, объявленные внутри SCHEMA_SQL: (имя, таблица, колонки)."""
    result = []
    for name, table, columns in INDEX_RE.findall(SCHEMA_SQL):
        cols = []
        for raw in columns.split(","):
            part = raw.strip().split()
            if part:
                cols.append(part[0].strip('"').lower())
        result.append((name, table.lower(), cols))
    return result


def _migrated_columns() -> set[str]:
    """Колонки, которые добавляются миграциями (значит, на старой БД их может не быть)."""
    source = inspect.getsource(database)
    return {name.lower() for name in MIGRATED_COLUMN_RE.findall(source)}


def _migrated_pairs() -> set[tuple[str, str]]:
    """То же, но с таблицей: `payments.channel_id` не делает мигрируемой
    `channels.channel_id` — раньше проверка путала одноимённые колонки разных таблиц.
    """
    source = inspect.getsource(database)
    return {(t.lower(), c.lower()) for t, c in MIGRATED_PAIR_RE.findall(source)}


# ==================== Разбор схемы ====================

def test_schema_defines_core_tables():
    for table in ("users", "channels", "listings", "listing_channels", "payments",
                  "reports", "audit_log", "moderation_mutes"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in SCHEMA_SQL


def test_schema_indexes_are_parsed():
    assert _schema_indexes(), "не удалось разобрать индексы из SCHEMA_SQL"


# ==================== Главное правило ====================

def test_no_schema_index_uses_migrated_column():
    migrated = _migrated_columns()
    assert "promoted_until" in migrated, "ожидаем, что promoted_until добавляется миграцией"

    offenders = []
    for name, table, columns in _schema_indexes():
        for column in columns:
            # Сравниваем таблицу+колонку: одинаковые имена есть в разных таблицах
            if (table, column) in _migrated_pairs():
                offenders.append(f"{name} ({table}.{column})")

    assert offenders == [], (
        "Эти индексы объявлены в SCHEMA_SQL, но ссылаются на колонки из миграций: "
        + ", ".join(offenders)
        + ". На существующей базе колонки ещё нет — индекс упадёт с UndefinedColumn. "
        "Создавайте такой индекс после ALTER TABLE в init_db()."
    )


def test_promoted_index_is_created_after_migrations():
    """Индекс по promoted_until должен создаваться в init_db после ALTER TABLE."""
    source = inspect.getsource(database)
    init_db_body = source.split("def init_db", 1)[1]
    assert "idx_listings_promoted" in init_db_body, (
        "индекс idx_listings_promoted должен создаваться в init_db"
    )
    assert init_db_body.index("ADD COLUMN IF NOT EXISTS promoted_until") \
        < init_db_body.index("idx_listings_promoted"), (
            "индекс idx_listings_promoted создаётся раньше, чем добавляется колонка"
        )


# ==================== Фото объявления ====================

def test_listing_photos_file_id_is_text():
    """В file_id пишется JSON payload фото от MAX — он длиннее 255 символов."""
    photos_table = SCHEMA_SQL.split("CREATE TABLE IF NOT EXISTS listing_photos", 1)[1]
    photos_table = photos_table.split(");", 1)[0]
    # комментарии в схеме не считаем: в них самих может упоминаться VARCHAR(255)
    body = "\n".join(
        line for line in photos_table.splitlines() if not line.strip().startswith("--")
    )
    assert "file_id TEXT" in body
    assert "VARCHAR(255)" not in body, "payload фото не влезает в 255 символов"


def test_photo_payload_migration_exists():
    """Существующие базы должны получить TEXT миграцией при старте."""
    source = inspect.getsource(database)
    assert "ALTER COLUMN file_id TYPE TEXT" in source
