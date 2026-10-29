"""Эфемерные плашки переживают перезапуск: их id лежат в базе, а не только в памяти.

Повод: после деплоя список id терялся (память пустеет, Redis на Amvera часто
недоступен), и «Оплата получена», «Одобрено» и «Очередь пуста» оставались в чате
навсегда — нажатие любой кнопки их больше не убирало.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.menu as menu
from config import ADMIN_USER_ID
from utils import db_guard, fsm


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.delete_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": "new-plate"}}}
    return api


def _patch_db(monkeypatch):
    """Подменяет таблицу service_messages словарём в памяти."""
    table: dict[int, list[str]] = {}

    def add(user_id, mid):
        rows = table.setdefault(int(user_id), [])
        if str(mid) not in rows:
            rows.append(str(mid))

    def pop(user_id):
        return table.pop(int(user_id), [])

    monkeypatch.setattr(db_guard, "db_ready", lambda: True)
    monkeypatch.setattr("models.add_service_message", add)
    monkeypatch.setattr("models.pop_service_messages", pop)
    return table


def test_plate_survives_a_restart(monkeypatch, fake_redis):
    """После перезапуска контейнера плашку всё равно найдём и удалим."""
    _patch_db(monkeypatch)
    fsm.clear(ADMIN_USER_ID)

    fsm.add_service_msg(ADMIN_USER_ID, "restart-1")

    # Перезапуск: память и Redis пусты, база — нет
    fake_redis.flushall()
    fsm.clear(ADMIN_USER_ID)

    assert fsm.pop_service_msgs(ADMIN_USER_ID) == ["restart-1"]


def test_plate_is_deleted_once_when_stored_in_both_places(monkeypatch, fake_redis):
    """Дубликат (Redis + база) не должен удаляться дважды."""
    _patch_db(monkeypatch)
    fsm.clear(ADMIN_USER_ID)

    fsm.add_service_msg(ADMIN_USER_ID, "both-1")

    assert fsm.pop_service_msgs(ADMIN_USER_ID) == ["both-1"]
    assert fsm.pop_service_msgs(ADMIN_USER_ID) == [], "второй раз уже пусто"


def test_action_removes_the_plate_after_a_restart(monkeypatch, fake_redis):
    """Нажатие кнопки удаляет плашку, даже если она записана только в базе."""
    _patch_db(monkeypatch)
    fsm.clear(ADMIN_USER_ID)
    fsm.add_service_msg(ADMIN_USER_ID, "from-db")
    fake_redis.flushall()
    fsm.clear(ADMIN_USER_ID)

    api = _api()
    _run(menu.cleanup_service_messages(api, ADMIN_USER_ID))

    api.delete_message.assert_awaited_once_with("from-db")


def test_plate_sending_still_registers_without_db(monkeypatch, fake_redis):
    """База недоступна — плашка остаётся в памяти, как раньше."""
    monkeypatch.setattr(db_guard, "db_ready", lambda: False)
    fsm.clear(ADMIN_USER_ID)

    fsm.add_service_msg(ADMIN_USER_ID, "memory-only")

    assert fsm.pop_service_msgs(ADMIN_USER_ID) == ["memory-only"]
