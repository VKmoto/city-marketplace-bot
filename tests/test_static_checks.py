"""Статическая проверка имён и тело миграций заполнения.

Две вещи, которые уже ломали прод:

1. код читал `row["..."]` из обычного курсора (кортежи) — `AttributeError`;
2. в ветке, которая редко выполняется, использовалось имя без импорта —
   `NameError: name 'Decimal' is not defined`.

Обе ловятся без базы: первая — тестами ниже на «кортежный» курсор, вторая —
проверкой AST по всему проекту.
"""
import pytest

import database
from pathlib import Path

from tools.check_names import check_file

ROOT = Path(__file__).resolve().parent.parent


def _dict_cursor(rows_by_table):
    """Курсор, отдающий словари, как RealDictCursor."""
    class Cursor:
        def __init__(self):
            self.current = None
            self.executed = []

        def execute(self, sql, params=None):
            self.executed.append((sql, params))
            for table in rows_by_table:
                if f"FROM {table}" in sql:
                    self.current = table
                    return

        def fetchone(self):
            return None

        def fetchall(self):
            return rows_by_table.get(self.current, [])

    return Cursor()


def _fake_conn(monkeypatch, cur):
    class Conn:
        def cursor(self, **kwargs):
            class Ctx:
                def __enter__(self_inner):
                    return cur

                def __exit__(self_inner, *exc):
                    return False
            return Ctx()

        def commit(self):
            pass

        def rollback(self):
            pass

    class Pool:
        def getconn(self):
            return Conn()

        def putconn(self, conn):
            pass

    monkeypatch.setattr(database, "_pool", Pool())
    return cur


# ==================== Заполнение истории платежей ====================

def test_backfill_payments_runs_the_loop_body(monkeypatch):
    """Тело цикла раньше не выполнялось в тестах — там и прятался NameError."""
    from decimal import Decimal

    cur = _dict_cursor({
        "payments": [{
            "payment_id": 1, "listing_id": 5, "amount": Decimal("99"),
            "kind": "promotion", "channel_id": None, "payout_id": None,
        }],
    })
    _fake_conn(monkeypatch, cur)
    # Платёж без channel_id (выделение): каналы берутся из публикаций объявления
    monkeypatch.setattr(database, "_published_channels",
                        lambda c, listing_id: [{"channel_id": -100}, {"channel_id": -200}])

    database._fill_payment_channels()  # не должно бросить NameError

    inserts = [sql for sql, _ in cur.executed if "INSERT INTO payment_channels" in sql]
    assert len(inserts) == 2, "выделение делится между двумя каналами"


# ==================== Проверка имён по всему проекту ====================

def test_no_undefined_names_in_project():
    """Ловит `NameError`-класс ошибок до запуска: импорты, опечатки, области."""
    problems = []
    for path in sorted(ROOT.rglob("*.py")):
        if any(part in {".git", "venv", "__pycache__", "tests"} for part in path.parts):
            continue
        problems.extend(check_file(path))
    assert problems == [], "\n".join(
        f"{p.relative_to(ROOT)}:{line}: '{name}' (область {scope})"
        for p, line, name, scope in problems
    )


def _write_tmp(name: str, content: str) -> Path:
    """Временный файл внутри проекта: системный tmp в песочнице недоступен.

    Каталог исключён из обхода (`tools.check_names.SKIP_DIRS`), чтобы образцы
    не попадали в проверку проекта.
    """
    directory = ROOT / ".tmp_check_names"
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clean_tmp_samples():
    yield
    directory = ROOT / ".tmp_check_names"
    if directory.is_dir():
        for leftover in directory.glob("*.py"):
            leftover.unlink(missing_ok=True)


def test_checker_detects_missing_import():
    sample = _write_tmp(
        "sample_missing.py",
        "def f():\n"
        "    return Decimal('1')  # нет импорта\n",
    )

    problems = check_file(sample)

    assert [name for _p, _line, name, _scope in problems] == ["Decimal"]


def test_checker_understands_comprehensions_and_locals():
    sample = _write_tmp(
        "sample_ok.py",
        "from decimal import Decimal\n"
        "import os\n"
        "\n"
        "def f(rows):\n"
        "    total = Decimal('0')\n"
        "    for row in rows:\n"
        "        total += Decimal(str(row['amount']))\n"
        "    names = [c['id'] for c in rows]\n"
        "    pairs = {k: v for k, v in os.environ.items()}\n"
        "    nested = lambda x: x + 1\n"
        "    return total, names, pairs, nested(1)\n",
    )

    assert check_file(sample) == []


def test_checker_skips_temporary_samples():
    """Каталог с образцами тестов не должен попадать в проверку проекта."""
    from tools.check_names import SKIP_DIRS

    assert ".tmp_check_names" in SKIP_DIRS
