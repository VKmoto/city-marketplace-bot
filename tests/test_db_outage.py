"""Авария базы: бот не навигирует, а говорит «сервис недоступен».

Живой случай: Postgres отдал `SSL SYSCALL error: EOF detected`, проверка согласия не
смогла прочитать данные, показала первый экран, кнопки перестали сохранять отметки —
человек «телепортировался» из панели в согласие и обратно.
"""
import asyncio
import time
from unittest.mock import AsyncMock

import pytest

import database
import handlers.router as router
from utils import db_guard, fsm

UID = 321


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fresh_process_clock(monkeypatch):
    """Как на свежем контейнере в CI: monotonic() маленький, а не миллионы секунд.

    Именно из-за этого падал GitHub Actions: бот считал, что «прошло мало времени»,
    и первое уведомление об аварии не отправлялось.
    """
    monkeypatch.setattr(db_guard.time, "monotonic", lambda: 3.0)


def _reset_db_state():
    database._db_down_until = 0.0
    database._db_down_since = None
    database._db_last_error = ""
    db_guard.reset_notice_state()


def setup_function():
    _reset_db_state()


def teardown_function():
    _reset_db_state()


# ==================== Состояние базы ====================

def test_db_available_by_default():
    assert database.db_available() is True


def test_db_marked_unavailable_for_cooldown(monkeypatch):
    database.mark_db_unavailable(RuntimeError("SSL SYSCALL error: EOF detected"))

    assert database.db_available() is False
    assert "EOF" in database.db_last_error()
    assert database.db_down_since() is not None


def test_db_recovers_after_successful_query():
    database.mark_db_unavailable(RuntimeError("down"))
    database.mark_db_available()

    assert database.db_available() is True
    assert database.db_down_since() is None
    assert database.db_last_error() == ""


def test_db_retried_after_cooldown(monkeypatch):
    database.mark_db_unavailable(RuntimeError("down"))
    # Сдвигаем «сейчас» за пределы паузы — бот снова пробует базу
    monkeypatch.setattr(database, "time", type("T", (), {
        "monotonic": staticmethod(lambda: time.monotonic() + database.DB_COOLDOWN_SECONDS + 1)
    }))

    assert database.db_available() is True


def test_get_conn_fails_fast_while_db_is_down(monkeypatch):
    """Пока база «лежит», запрос не ждёт таймаут — сразу понятная ошибка."""
    database.mark_db_unavailable(RuntimeError("down"))
    called = []
    monkeypatch.setattr(database, "_pool", type("P", (), {
        "getconn": lambda self: called.append(1)
    })())

    try:
        database.get_conn()
    except database.DBUnavailable:
        pass
    else:
        raise AssertionError("ожидали DBUnavailable")

    assert called == [], "пул не должен дёргаться во время паузы"


# ==================== Поведение бота ====================

def test_callback_does_not_navigate_when_db_is_down(monkeypatch, fake_redis):
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-1"}}}
    dispatched = []
    monkeypatch.setattr(router, "import_module", lambda name: dispatched.append(name))
    database.mark_db_unavailable(RuntimeError("down"))
    fsm.clear(UID)

    _run(router.handle_callback(
        {"payload": "admin_open", "user": {"user_id": UID}}, api
    ))

    assert dispatched == [], "никакой навигации во время аварии"
    text = api.send_message.await_args.kwargs["text"]
    assert "недоступен" in text
    assert "кнопк" in text.lower(), "человеку должно быть понятно, что делать"


def test_message_does_not_open_scenarios_when_db_is_down(monkeypatch, fake_redis):
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-2"}}}
    database.mark_db_unavailable(RuntimeError("down"))
    fsm.clear(UID)

    _run(router.handle_message(
        {"sender": {"user_id": UID}, "body": {"text": "привет"}}, api
    ))

    texts = [call.kwargs["text"] for call in api.send_message.await_args_list]
    assert db_guard.DB_NOTICE_TEXT in texts, "пользователю — понятная плашка"


def test_first_notice_is_not_swallowed_on_fresh_process(monkeypatch, fake_redis):
    """Регрессия CI: на свежем контейнере monotonic() меньше интервала.

    Раньше «ещё не отправляли» хранилось как 0.0, и на раннере, где monotonic() = 5 с,
    условие «прошло 300 с» не выполнялось — первая плашка не уходила вовсе.
    """
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-0"}}}
    db_guard.reset_notice_state()
    monkeypatch.setattr(db_guard.time, "monotonic", lambda: 5.0)

    _run(db_guard.notify_unavailable(api, UID, admin_id=999))

    texts = [call.kwargs["text"] for call in api.send_message.await_args_list]
    assert db_guard.DB_NOTICE_TEXT in texts, "первая плашка должна уйти"
    assert any("База данных недоступна" in t for t in texts), "и админу тоже"


def test_notice_is_throttled(fake_redis):
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-3"}}}

    _run(db_guard.notify_unavailable(api, UID))
    _run(db_guard.notify_unavailable(api, UID))

    assert api.send_message.await_count == 1, "одна плашка на пять минут"


def test_admin_is_warned_once(monkeypatch, fake_redis):
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-4"}}}
    database.mark_db_unavailable(RuntimeError("SSL EOF"))

    _run(db_guard.notify_unavailable(api, UID, admin_id=999))
    _run(db_guard.notify_unavailable(api, UID + 1, admin_id=999))

    admin_calls = [
        call for call in api.send_message.await_args_list
        if call.kwargs.get("user_id") == 999
    ]
    assert len(admin_calls) == 1, "админа не спамим"
    assert "SSL EOF" in admin_calls[0].kwargs["text"]


def test_normal_flow_works_when_db_is_up(monkeypatch, fake_redis):
    """Проверка, что гейт не блокирует всё подряд: при живой базе идём в обработчик."""
    api = AsyncMock()
    dispatched = []
    monkeypatch.setattr(router, "import_module", lambda name: dispatched.append(name))
    monkeypatch.setattr(router, "menu", None, raising=False)
    monkeypatch.setattr(router, "_safe_upsert_user", lambda *a, **k: None)
    monkeypatch.setattr(router.fsm, "get_state", lambda uid: (fsm.S.IDLE, {}, None))
    # согласие получено
    import handlers.menu as menu
    monkeypatch.setattr(menu, "has_consent", lambda uid: True)
    monkeypatch.setattr(menu, "cleanup_service_messages", AsyncMock())
    fsm.clear(UID)

    _run(router.handle_callback(
        {"payload": "admin_open", "user": {"user_id": UID}}, api
    ))

    assert dispatched == ["handlers.admin"]
