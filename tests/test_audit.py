"""Тесты журнала действий: форматирование записей и запись при ключевых действиях."""
import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.moderator as mod
from config import ADMIN_USER_ID
from utils import audit
from utils import fsm

CHANNEL_ID = 10
OWNER_ID = 100


def _run(coro):
    return asyncio.run(coro)


def _sample_row(**kwargs) -> dict:
    row = {
        "action": audit.ACTION_APPROVE,
        "actor_id": 55,
        "username": "Владимир",
        "entity": "listing",
        "entity_id": "77",
        "details": None,
        "created_at": datetime(2026, 10, 1, 14, 30),
    }
    row.update(kwargs)
    return row


# ==================== Форматирование ====================

def test_format_entry_is_readable():
    line = audit.format_entry(_sample_row())
    # created_at в БД — UTC; пользователю показываем московское (14:30 UTC → 17:30 MSK)
    assert "01.10 17:30" in line
    assert "Объявление одобрено" in line
    assert "Владимир" in line
    assert "listing #77" in line


def test_format_entry_includes_details():
    line = audit.format_entry(_sample_row(action=audit.ACTION_REJECT, details="спам"))
    assert "спам" in line


def test_format_entry_without_username_falls_back_to_id():
    line = audit.format_entry(_sample_row(username=None))
    assert "55" in line


def test_unknown_action_is_shown_as_is():
    assert audit.title("some_new_action") == "some_new_action"
    assert audit.title(None) == "?"


def test_format_log_respects_message_limit():
    rows = [_sample_row(details="x" * 500) for _ in range(30)]
    assert len(audit.format_log(rows, limit_chars=1000)) <= 1000


# ==================== Запись действий ====================

def _setup(monkeypatch):
    monkeypatch.setattr(mod, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL_ID, "title": "Москва", "city": "Москва", "is_paused": False},
    ])
    monkeypatch.setattr(mod, "is_moderator_of", lambda uid, cid: True)
    monkeypatch.setattr(mod, "is_channel_owner", lambda uid, cid: uid == OWNER_ID)
    monkeypatch.setattr(mod, "get_channel", lambda cid: {
        "channel_id": CHANNEL_ID, "title": "Москва", "city": "Москва", "is_paused": False,
    })
    monkeypatch.setattr(mod, "get_channel_moderators", lambda cid: {
        "owner_user_id": OWNER_ID, "owner_username": "Владелец", "moderators": [],
    })
    # после отклонения бот открывает следующее объявление из очереди
    monkeypatch.setattr(mod, "get_listings_for_moderation", lambda cid, limit=1: [])
    # карточка канала показывает число платных разделов
    monkeypatch.setattr(mod, "get_channel_placement_prices", lambda cid: [])


def test_reject_is_logged(monkeypatch, fake_redis):
    _setup(monkeypatch)
    logged = []
    monkeypatch.setattr(mod, "log_action", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(mod, "reject_listing_in_channel", lambda *a, **k: None)
    monkeypatch.setattr(mod, "get_listing", lambda lid: {"listing_id": lid, "title": "Товар",
                                                         "seller_id": 900})
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-1")
    fsm.set_state(OWNER_ID, mod.S.MOD_REJECT_REASON)
    fsm.update_data(OWNER_ID, current_listing_id=77, current_channel_id=CHANNEL_ID)

    _run(mod.on_message({"sender": {"user_id": OWNER_ID}, "body": {"text": "спам и обман"}}, api))

    assert logged and logged[0][0] == OWNER_ID
    assert logged[0][1] == audit.ACTION_REJECT
    assert logged[0][2] == "listing"


def test_pause_is_logged(monkeypatch, fake_redis):
    _setup(monkeypatch)
    logged = []
    monkeypatch.setattr(mod, "log_action", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(mod, "set_channel_paused", lambda *a, **k: None)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-2")
    fsm.set_state(OWNER_ID, mod.S.MOD_PAUSE_REASON)
    fsm.update_data(OWNER_ID, channel_id=CHANNEL_ID)

    _run(mod.on_message({"sender": {"user_id": OWNER_ID}, "body": {"text": "уезжаю"}}, api))

    assert logged and logged[0][1] == audit.ACTION_CHANNEL_PAUSE


def test_moderator_removal_is_logged(monkeypatch, fake_redis):
    _setup(monkeypatch)
    logged = []
    monkeypatch.setattr(mod, "log_action", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(mod, "remove_moderator", lambda uid, cid: True)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-3")

    _run(mod.on_callback(
        {"payload": "mod_team_del:200", "user": {"user_id": OWNER_ID}}, api
    ))

    assert logged and logged[0][1] == audit.ACTION_MOD_REMOVE
    assert logged[0][3] == 200


def test_owner_sees_channel_journal(monkeypatch, fake_redis):
    _setup(monkeypatch)
    monkeypatch.setattr(mod, "get_channel_audit", lambda cid, limit=10: [_sample_row()])
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-4")

    _run(mod.on_callback({"payload": "mod_audit", "user": {"user_id": OWNER_ID}}, api))

    text = api.update_message.await_args.args[1]
    assert "Журнал канала" in text and "Владимир" in text


def test_plain_moderator_cannot_see_channel_journal(monkeypatch, fake_redis):
    _setup(monkeypatch)
    called = []
    monkeypatch.setattr(mod, "get_channel_audit", lambda cid, limit=10: called.append(cid) or [])
    api = AsyncMock()
    plain = 200
    monkeypatch.setattr(mod, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL_ID, "title": "Москва", "city": "Москва", "is_paused": False},
    ])
    fsm.clear(plain)
    fsm.set_msg_id(plain, "m-5")

    _run(mod.on_callback({"payload": "mod_audit", "user": {"user_id": plain}}, api))

    assert called == []
    # отказ приходит плашкой без кнопок, панель остаётся с действиями
    assert "только владельцу" in api.send_message.await_args.kwargs["text"]


def test_admin_sees_global_journal(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    monkeypatch.setattr(admin, "get_audit_log", lambda limit=15: [_sample_row()])
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-1")

    _run(admin.on_callback({"payload": "admin_audit", "user": {"user_id": ADMIN_USER_ID}}, api))

    text = api.update_message.await_args.args[1]
    assert "Журнал действий" in text
    assert "Объявление одобрено" in text


def test_admin_journal_empty_state(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    monkeypatch.setattr(admin, "get_audit_log", lambda limit=15: [])
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-2")

    _run(admin.on_callback({"payload": "admin_audit", "user": {"user_id": ADMIN_USER_ID}}, api))

    assert "пуст" in api.send_message.await_args.kwargs["text"]
