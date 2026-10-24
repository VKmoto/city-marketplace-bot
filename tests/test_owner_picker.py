"""Выбор владельца канала из списка последних подключившихся.

В MAX у людей нет ника, а `user_id` в личном чате не посмотреть — вводить его руками
почти невозможно. Поэтому админ выбирает владельца кнопкой из тех, кто первым написал
боту; ручной ввод остаётся как резервный путь.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import models
from keyboards import kb_owner_picker
from utils import fsm

ADMIN_ID = 1
CHANNEL_ID = -100


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb: dict) -> set:
    return {
        btn.get("payload") for row in kb["payload"]["buttons"] for btn in row
    }


def _channel(**kwargs) -> dict:
    row = {
        "channel_id": CHANNEL_ID, "title": "Барахолка", "city": "Москва",
        "is_paused": False, "owner_user_id": None,
    }
    row.update(kwargs)
    return row


def _users(count: int = 3) -> list[dict]:
    return [
        {"user_id": 500 + i, "username": f"user{i}" if i % 2 == 0 else None}
        for i in range(count)
    ]


def _setup(monkeypatch, *, users=None, total=3, owner=None):
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_channel", lambda cid: _channel(owner_user_id=owner))
    monkeypatch.setattr(admin, "list_recent_users", lambda limit=10: (_users() if users is None else users))
    monkeypatch.setattr(admin, "count_users", lambda: total)
    monkeypatch.setattr(admin, "get_user", lambda uid: {"user_id": uid, "username": "owner_name"})
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(admin, "list_pending_payments", lambda limit=10: [])


def test_owner_picker_lists_recent_users(monkeypatch, fake_redis):
    """Админ выбирает владельца кнопкой — user_id добывать не нужно."""
    _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-1")

    _run(admin._render_owner_picker(ADMIN_ID, api, "a-1", CHANNEL_ID))

    text = api.update_message.await_args.args[1]
    assert "Показаны 3 из 3" in text
    kb = api.update_message.await_args.kwargs["attachments"][0]
    payloads = _payloads(kb)
    assert "admin_owner_pick:-100:500" in payloads
    assert "admin_owner_pick:-100:502" in payloads
    assert "admin_ch_owner_manual:-100" in payloads
    # «Снять владельца» появляется только когда владелец уже есть
    assert "admin_owner_clear:-100" not in payloads


def test_owner_picker_shows_how_many_exist(monkeypatch, fake_redis):
    """Если десяти ещё нет — показываем, сколько есть."""
    _setup(monkeypatch, users=_users(2), total=2)
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-2")

    _run(admin._render_owner_picker(ADMIN_ID, api, "a-2", CHANNEL_ID))

    text = api.update_message.await_args.args[1]
    assert "Показаны 2 из 2" in text


def test_owner_picker_without_users_explains_what_to_do(monkeypatch, fake_redis):
    _setup(monkeypatch, users=[], total=0)
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-3")

    _run(admin._render_owner_picker(ADMIN_ID, api, "a-3", CHANNEL_ID))

    text = api.update_message.await_args.args[1]
    assert "Пока никто не писал боту" in text
    kb = api.update_message.await_args.kwargs["attachments"][0]
    assert "admin_ch_owner_manual:-100" in _payloads(kb)


def test_picker_marks_current_owner_and_allows_removal(monkeypatch, fake_redis):
    _setup(monkeypatch, owner=500)
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-4")

    _run(admin._render_owner_picker(ADMIN_ID, api, "a-4", CHANNEL_ID))

    text = api.update_message.await_args.args[1]
    assert "Сейчас владелец: owner_name" in text
    kb = api.update_message.await_args.kwargs["attachments"][0]
    assert "admin_owner_clear:-100" in _payloads(kb)


def test_picking_user_sets_owner_and_notifies(monkeypatch, fake_redis):
    _setup(monkeypatch)
    assigned = []
    notified = []
    monkeypatch.setattr(admin, "set_channel_owner", lambda cid, uid: assigned.append((cid, uid)))

    async def fake_notify(api, owner_id, channel_id):
        notified.append((owner_id, channel_id))

    monkeypatch.setattr(admin, "_notify_new_owner", fake_notify)
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-5")

    _run(admin.on_callback(
        {"payload": f"admin_owner_pick:{CHANNEL_ID}:500", "user": {"user_id": ADMIN_ID}}, api
    ))

    assert assigned == [(CHANNEL_ID, 500)]
    assert notified == [(500, CHANNEL_ID)]


def test_clearing_owner_assigns_none(monkeypatch, fake_redis):
    _setup(monkeypatch, owner=500)
    assigned = []
    monkeypatch.setattr(admin, "set_channel_owner", lambda cid, uid: assigned.append((cid, uid)))
    monkeypatch.setattr(admin, "_notify_new_owner", AsyncMock(return_value=None))
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-6")

    _run(admin.on_callback(
        {"payload": f"admin_owner_clear:{CHANNEL_ID}", "user": {"user_id": ADMIN_ID}}, api
    ))

    assert assigned == [(CHANNEL_ID, None)]


def test_manual_entry_still_available(monkeypatch, fake_redis):
    """Ручной ввод @username/id остаётся: не всех видно в списке из десяти."""
    _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-7")

    _run(admin.on_callback(
        {"payload": f"admin_ch_owner_manual:{CHANNEL_ID}", "user": {"user_id": ADMIN_ID}}, api
    ))

    assert fsm.get_state(ADMIN_ID)[0] == admin.S.ADMIN_CH_OWNER
    text = api.update_message.await_args.args[1]
    assert "user_id или @username" in text


def test_owner_keyboard_has_both_paths():
    kb = kb_owner_picker(_users(2), CHANNEL_ID, has_owner=True)
    payloads = _payloads(kb)
    assert "admin_owner_pick:-100:500" in payloads
    assert "admin_ch_owner_manual:-100" in payloads
    assert "admin_owner_clear:-100" in payloads
    assert "admin_ch_open:-100" in payloads
