"""Миграции схемы: расширение денежных колонок и курсоры в init_db.

Регрессия: после расширения колонок до DECIMAL(14,2) бот не запускался —
в `init_db` курсор обычный (строки-кортежи), а код читал `row["numeric_precision"]`.
Такие ошибки не видно на тестах, которые ходят через `db_cursor()`, потому что там
курсор словарный. Поэтому здесь проверяем именно «кортежный» режим.
"""
import asyncio

import database
from database import _row_value, _widen_money_column


class TupleCursor:
    """Курсор как в init_db: fetchone возвращает кортеж."""

    def __init__(self, precision=10, fail_alter=False):
        self.precision = precision
        self.fail_alter = fail_alter
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if sql.strip().upper().startswith("ALTER TABLE") and self.fail_alter:
            raise RuntimeError("permission denied")

    def fetchone(self):
        return (self.precision,)


class DictCursor(TupleCursor):
    def fetchone(self):
        return {"numeric_precision": self.precision}


def test_row_value_handles_both_cursor_shapes():
    assert _row_value({"numeric_precision": 10}, "numeric_precision") == 10
    assert _row_value((10,), "numeric_precision") == 10
    assert _row_value(None, "numeric_precision") is None


def test_widen_column_works_with_tuple_cursor():
    """Главная регрессия: кортеж не должен ронять запуск бота."""
    cur = TupleCursor(precision=10)

    _widen_money_column(cur, "listings", "price")

    alters = [sql for sql, _ in cur.executed if "ALTER TABLE" in sql]
    assert alters, "колонку нужно расширить"
    assert "DECIMAL(14,2)" in alters[0]


def test_widen_column_skips_when_precision_is_enough():
    cur = TupleCursor(precision=18)

    _widen_money_column(cur, "listings", "price")

    assert not [sql for sql, _ in cur.executed if "ALTER TABLE" in sql]


def test_widen_column_also_works_with_dict_cursor():
    cur = DictCursor(precision=8)

    _widen_money_column(cur, "payments", "amount")

    assert [sql for sql, _ in cur.executed if "ALTER TABLE" in sql]


def test_failed_alter_does_not_crash_startup(caplog):
    """Миграция упала — бот всё равно стартует, цена просто не сохранится."""
    cur = TupleCursor(precision=10, fail_alter=True)

    _widen_money_column(cur, "listings", "price")  # не должно бросить исключение

    assert cur.executed


class FakeConn:
    """Соединение, запоминающее, какой курсор у него попросили."""

    def __init__(self, cursor):
        self._cursor = cursor
        self.factories = []
        self.committed = False

    def cursor(self, **kwargs):
        self.factories.append(kwargs.get("cursor_factory"))
        return _FakeCursorCtx(self._cursor)

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


class _FakeCursorCtx:
    def __init__(self, cursor):
        self.cursor = cursor

    def __enter__(self):
        return self.cursor

    def __exit__(self, *exc):
        return False


def test_backfill_helpers_use_dict_cursor(monkeypatch):
    """Хелперы читают `row["..."]`, значит курсор обязан быть словарным."""
    import psycopg2.extras as extras

    cur = DictCursor()
    cur.fetchall = lambda: []
    conn = FakeConn(cur)

    class Pool:
        def getconn(self):
            return conn

        def putconn(self, c):
            pass

    monkeypatch.setattr(database, "_pool", Pool())

    database._fill_search_text()

    assert extras.RealDictCursor in conn.factories, conn.factories
