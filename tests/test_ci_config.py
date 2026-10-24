"""CI: проверка конфигурации GitHub Actions.

Сам workflow живёт в `.github/workflows/tests.yml`. Здесь — страховка, что он
не сломается молча: YAML с табами невалиден, забытый шаг означает, что тесты
«прогоняются» без тестов.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_workflow_exists():
    assert WORKFLOW.is_file(), "нет .github/workflows/tests.yml — CI не запустится"


def test_workflow_has_no_tabs():
    """YAML не допускает табы в отступах — файл просто не распарсится."""
    assert "\t" not in _text(), "в workflow табы: замените на пробелы"


def test_workflow_runs_on_push_and_pull_request():
    text = _text()
    assert re.search(r"^on:", text, re.M), "нет триггеров"
    assert "push:" in text
    assert "pull_request:" in text


def test_workflow_runs_tests_and_name_check():
    text = _text()
    assert "python -m pytest" in text, "шаг с тестами потерян"
    assert "tools/check_names.py" in text, "шаг проверки имён потерян"
    assert "tools/check_docs.py" in text, "шаг сверки документации потерян"


def test_workflow_installs_dev_requirements():
    text = _text()
    assert "requirements-dev.txt" in text, "без dev-зависимостей нет pytest и fakeredis"


def test_workflow_uses_python_312():
    assert 'python-version: "3.12"' in _text()


def test_workflow_tests_do_not_need_secrets():
    """Тесты не должны требовать токен: иначе CI упадёт на форке и в PR извне."""
    text = _text()
    assert "secrets." not in text, "в workflow не должно быть секретов"


def test_workflow_cancels_outdated_runs():
    assert "cancel-in-progress: true" in _text()


def test_temp_dirs_are_gitignored():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".tmp_check_names/" in ignore
    assert "__pycache__/" in ignore
    assert "pytest-of-*/" in ignore
