"""Проверка «вечных» уведомлений: `api.send_message` мимо `notify`.

Живой баг: уведомления уходили прямым `send_message`, не попадали в сервисные
сообщения и оставались в чате навсегда. Теперь это ловится статически — и в тестах,
и в CI.
"""
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.check_ephemeral import ALLOWED, ALLOWED_FUNCTIONS, check

# Системный tmp в песочнице недоступен, поэтому образцы пишем внутрь проекта
SAMPLES = ROOT / ".tmp_check_ephemeral"


@pytest.fixture(autouse=True)
def _clean_samples():
    yield
    shutil.rmtree(SAMPLES, ignore_errors=True)


def _project(files: dict[str, str]) -> Path:
    shutil.rmtree(SAMPLES, ignore_errors=True)
    for rel, content in files.items():
        path = SAMPLES / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return SAMPLES


def test_project_has_no_direct_notifications():
    """Основная проверка: в настоящем проекте прямых уведомлений нет."""
    assert check() == []


def test_checker_catches_direct_send_message():
    root = _project({
        "handlers/sample.py": (
            "async def notify_user(api, user_id):\n"
            "    await api.send_message(user_id=user_id, text='привет')\n"
        ),
    })

    problems = check(root)

    assert problems, "прямой send_message должен считаться ошибкой"
    assert "notify_user" in problems[0]


def test_checker_ignores_allowed_module():
    root = _project({
        "utils/notify.py": (
            "async def send_warning(api, user_id):\n"
            "    await api.send_message(user_id=user_id, text='плашка')\n"
        ),
    })

    assert check(root) == []


def test_checker_ignores_allowed_function():
    root = _project({
        "handlers/admin.py": (
            "async def _forget_user(api, user_id):\n"
            "    await api.send_message(user_id=user_id, text='данные удалены')\n"
        ),
    })

    assert check(root) == []


def test_allowed_entries_explain_themselves():
    """Разрешения должны быть объяснены, иначе они превращаются в свалку."""
    for key, reason in {**ALLOWED, **ALLOWED_FUNCTIONS}.items():
        assert reason and len(reason) > 10, key
