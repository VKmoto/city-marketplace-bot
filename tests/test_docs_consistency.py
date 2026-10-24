"""Документация должна совпадать с кодом.

Проверяются те же вещи, что и в `tools/check_docs.py`: переменные окружения,
маршруты, ссылки на документы, числа сроков хранения и редакция документов.
Число тестов сверяет только сам скрипт (`--tests`): внутри прогона считать набор
заново нельзя.
"""
from tools import check_docs


def test_docs_match_code():
    problems = check_docs.run()
    assert problems == [], "\n".join(problems)


def test_docs_checker_detects_env_drift(monkeypatch):
    """Страховка: проверка действительно ловит расхождение, а не всегда молчит."""
    monkeypatch.setattr(check_docs, "env_vars_in_code", lambda: {"NEW_VAR"})
    monkeypatch.setattr(check_docs, "env_vars_in_readme", lambda: set())

    problems = check_docs.run()

    assert any("NEW_VAR" in problem for problem in problems)


def test_docs_checker_detects_broken_link(monkeypatch):
    monkeypatch.setattr(
        check_docs, "doc_links_from_readme", lambda: {"docs/NO-SUCH-FILE.md"}
    )

    problems = check_docs.run()

    assert any("NO-SUCH-FILE" in problem for problem in problems)


def test_docs_checker_numbers_follow_config(monkeypatch):
    monkeypatch.setattr(check_docs, "config_numbers", lambda: {"BACKUP_HOUR": 4})
    monkeypatch.setattr(check_docs, "readme_defaults", lambda: {"BACKUP_HOUR": "(2)"})

    problems = check_docs.run()

    assert any("BACKUP_HOUR" in problem for problem in problems)
