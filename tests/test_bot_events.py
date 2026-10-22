"""События MAX: bot_added, dialog_cleared, chat_title_changed, bot_removed."""
import asyncio
from unittest.mock import AsyncMock

import bot as bot_module
import handlers.admin as admin
import models
from config import ADMIN_USER_ID
from utils import fsm
from utils.fsm import S


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    api.update_message.return_value = True
    api.get_chat.return_value = {"title": "Барахолка", "type": "channel"}
    return api


# ==================== bot_added: chat_id приходит сам ====================

def test_bot_added_offers_channel_to_admin(monkeypatch, fake_redis):
    offered = []

    async def fake_offer(api, chat_id, title, is_channel=True):
        offered.append((chat_id, title, is_channel))

    monkeypatch.setattr(admin, "offer_new_channel", fake_offer)
    api = _api()

    _run(bot_module.dispatch_update({
        "update_type": "bot_added",
        "timestamp": 1,
        "chat_id": -100123456,
        "is_channel": True,
        "user": {"user_id": 555},
    }, api))

    assert offered == [(-100123456, "Барахолка", True)]


def test_offer_button_carries_chat_id(fake_redis):
    api = _api()

    _run(admin.offer_new_channel(api, -100777, "Барахолка"))

    kb = api.send_message.await_args.kwargs["attachments"][0]
    payloads = [b["payload"] for row in kb["payload"]["buttons"] for b in row]
    assert "admin_ch_from_add:-100777" in payloads


def test_adding_channel_by_button_asks_only_city(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    api = _api()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "m-1")

    _run(admin.on_callback(
        {"payload": "admin_ch_from_add:-100777", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    state, data, _ = fsm.get_state(ADMIN_USER_ID)
    assert state == S.ADMIN_CH_ADD_CITY
    assert data.get("new_channel_id") == -100777
    assert "город" in api.update_message.await_args.args[1]


# ==================== dialog_cleared: сбрасываем экран ====================

def test_dialog_cleared_resets_screen(monkeypatch, fake_redis):
    """После очистки переписки старый mid недействителен — забываем его."""
    fsm.clear(ADMIN_USER_ID)
    fsm.set_state(ADMIN_USER_ID, S.SELLER_TITLE, title="черновик")
    fsm.set_msg_id(ADMIN_USER_ID, "old-mid")

    _run(bot_module.dispatch_update({
        "update_type": "dialog_cleared",
        "chat_id": ADMIN_USER_ID,
        "user": {"user_id": ADMIN_USER_ID},
    }, _api()))

    state, data, msg_id = fsm.get_state(ADMIN_USER_ID)
    assert state == S.IDLE
    assert msg_id is None
    assert data.get("title") is None


# ==================== chat_title_changed / bot_removed ====================

def test_chat_title_changed_updates_db(monkeypatch, fake_redis):
    updated = []
    monkeypatch.setattr(models, "get_channel", lambda cid: {"channel_id": cid, "title": "Старое"})
    monkeypatch.setattr(models, "update_channel_title", lambda cid, title: updated.append((cid, title)))

    _run(bot_module.dispatch_update({
        "update_type": "chat_title_changed",
        "chat_id": 42,
        "title": "Новое название",
    }, _api()))

    assert updated == [(42, "Новое название")]


def test_bot_removed_deactivates_channel(monkeypatch, fake_redis):
    deactivated = []
    monkeypatch.setattr(models, "get_channel", lambda cid: {"channel_id": cid})
    monkeypatch.setattr(models, "deactivate_channel", lambda cid: deactivated.append(cid))

    _run(bot_module.dispatch_update({
        "update_type": "bot_removed",
        "chat_id": 42,
    }, _api()))

    assert deactivated == [42]


# ==================== @username вместо id ====================

def test_resolve_user_reference_accepts_numbers():
    assert models.resolve_user_reference("123") == 123
    assert models.resolve_user_reference(" @123 ") == 123
    assert models.resolve_user_reference("") is None
    assert models.resolve_user_reference("@") is None


def test_subscription_includes_chat_events():
    from max_api import WEBHOOK_UPDATE_TYPES

    for kind in ("bot_added", "bot_removed", "chat_title_changed", "dialog_cleared"):
        assert kind in WEBHOOK_UPDATE_TYPES
