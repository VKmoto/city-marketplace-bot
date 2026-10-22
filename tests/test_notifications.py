"""Тесты уведомлений модераторам и тихого режима (правила из договорённостей)."""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.moderator as mod
import handlers.seller as seller
from config import ADMIN_USER_ID
from keyboards import kb_mute_settings
from utils import audit, notify
from utils import fsm

CHANNEL_ID = 10
OWNER_ID = 100
MODERATOR_ID = 200
SELLER_ID = 300


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb) -> set:
    return {btn["payload"] for row in kb["payload"]["buttons"] for btn in row}


# ==================== Клавиатура и форматирование ====================

def test_mute_keyboard_offers_1_3_24_hours():
    payloads = _payloads(kb_mute_settings("mod_mute", "mod_settings"))
    assert {"mod_mute:1", "mod_mute:3", "mod_mute:24"} <= payloads
    assert "mod_mute:0" not in payloads  # выключить можно только когда включено


def test_mute_keyboard_has_off_button_when_muted():
    payloads = _payloads(kb_mute_settings("mod_mute", "mod_settings", is_muted_now=True))
    assert "mod_mute:0" in payloads


def test_mute_status_text(monkeypatch):
    monkeypatch.setattr(notify, "get_mute_until", lambda uid, cid=None: None)
    assert "включены" in notify.mute_status_text(OWNER_ID, CHANNEL_ID)

    until = datetime(2026, 10, 1, 18, 0)  # в БД это UTC
    monkeypatch.setattr(notify, "get_mute_until", lambda uid, cid=None: until)
    text = notify.mute_status_text(OWNER_ID, CHANNEL_ID)
    assert "Тихий режим до 01.10 21:00" in text, "показываем московское время"


# ==================== Рассылка по каналу ====================

def test_notify_staff_skips_muted_and_seller(monkeypatch):
    monkeypatch.setattr(notify, "get_channel_staff", lambda cid: [
        {"user_id": OWNER_ID, "is_owner": True},
        {"user_id": MODERATOR_ID, "is_owner": False},
        {"user_id": SELLER_ID, "is_owner": False},
    ])
    monkeypatch.setattr(notify, "is_muted", lambda uid, cid=None: uid == MODERATOR_ID)
    api = AsyncMock()

    sent = _run(notify.notify_channel_staff(
        api, CHANNEL_ID, "Новое объявление", skip_user_id=SELLER_ID
    ))

    assert sent == 1
    recipients = [call.kwargs["user_id"] for call in api.send_message.await_args_list]
    assert recipients == [OWNER_ID]


def test_notify_staff_survives_send_error(monkeypatch):
    monkeypatch.setattr(notify, "get_channel_staff", lambda cid: [
        {"user_id": 1, "is_owner": True},
        {"user_id": 2, "is_owner": False},
    ])
    monkeypatch.setattr(notify, "is_muted", lambda uid, cid=None: False)
    api = AsyncMock()

    async def flaky(user_id=None, **kwargs):
        if user_id == 1:
            raise RuntimeError("MAX недоступен")
        return {"ok": True}

    api.send_message = AsyncMock(side_effect=flaky)
    assert _run(notify.notify_channel_staff(api, CHANNEL_ID, "текст")) == 1


def test_new_listing_notifies_each_city(monkeypatch):
    calls = []

    async def fake_notify(api, channel_id, text, attachments=None, skip_user_id=None):
        calls.append((channel_id, skip_user_id, text))
        return 1

    monkeypatch.setattr(seller.notify, "notify_channel_staff", fake_notify)
    monkeypatch.setattr(seller.notify, "channel_label", lambda cid: f"канал {cid}")
    api = AsyncMock()
    data = {"title": "Велосипед", "price": 5000, "selected_cities": [10, 20]}

    _run(seller._notify_moderators(api, SELLER_ID, data))

    assert [c[0] for c in calls] == [10, 20]
    assert all(c[1] == SELLER_ID for c in calls)     # продавцу не шлём
    assert "Велосипед" in calls[0][2]


# ==================== Тихий режим модератора ====================

def _setup(monkeypatch, owner_id=OWNER_ID):
    monkeypatch.setattr(mod, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL_ID, "title": "Москва", "city": "Москва", "is_paused": False},
    ])
    monkeypatch.setattr(mod, "is_moderator_of", lambda uid, cid: True)
    monkeypatch.setattr(mod, "is_channel_owner", lambda uid, cid: uid == owner_id)
    monkeypatch.setattr(mod, "get_channel", lambda cid: {
        "channel_id": CHANNEL_ID, "title": "Москва", "city": "Москва", "is_paused": False,
    })
    monkeypatch.setattr(mod, "get_channel_moderators", lambda cid: {
        "owner_user_id": owner_id, "owner_username": "Владелец", "moderators": [],
    })
    monkeypatch.setattr(mod, "get_mute_until", lambda uid, cid=None: None)
    monkeypatch.setattr(mod, "is_muted", lambda uid, cid=None: False)
    # экран состояния берёт данные через utils.notify — подменяем и там
    monkeypatch.setattr(notify, "get_mute_until", lambda uid, cid=None: None)
    monkeypatch.setattr(notify, "is_muted", lambda uid, cid=None: False)
    monkeypatch.setattr(mod, "log_action", lambda *a, **k: None)


def test_moderator_mute_notifies_owner(monkeypatch, fake_redis):
    _setup(monkeypatch)
    muted = []
    notified = []

    async def fake_notify_owner(api, owner_id, moderator_id, channel_id, until):
        notified.append((owner_id, moderator_id, channel_id))

    monkeypatch.setattr(mod, "set_mute", lambda uid, cid, hours: muted.append((uid, cid, hours)))
    monkeypatch.setattr(mod.notify, "notify_owner_about_mute", fake_notify_owner)
    api = AsyncMock()
    fsm.clear(MODERATOR_ID)
    fsm.set_msg_id(MODERATOR_ID, "m-1")

    _run(mod.on_callback({"payload": "mod_mute:3", "user": {"user_id": MODERATOR_ID}}, api))

    assert muted == [(MODERATOR_ID, CHANNEL_ID, 3)]
    assert notified == [(OWNER_ID, MODERATOR_ID, CHANNEL_ID)]


def test_owner_mute_does_not_notify_anyone(monkeypatch, fake_redis):
    _setup(monkeypatch)
    muted = []
    notified = []

    async def fake_notify_owner(*args, **kwargs):
        notified.append(args)

    monkeypatch.setattr(mod, "set_mute", lambda uid, cid, hours: muted.append((uid, cid, hours)))
    monkeypatch.setattr(mod.notify, "notify_owner_about_mute", fake_notify_owner)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-2")

    _run(mod.on_callback({"payload": "mod_mute:24", "user": {"user_id": OWNER_ID}}, api))

    assert muted == [(OWNER_ID, CHANNEL_ID, 24)]
    assert notified == []


def test_mute_is_logged(monkeypatch, fake_redis):
    _setup(monkeypatch)
    logged = []
    monkeypatch.setattr(mod, "set_mute", lambda uid, cid, hours: None)
    monkeypatch.setattr(mod, "log_action", lambda *a, **k: logged.append(a))
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-3")

    _run(mod.on_callback({"payload": "mod_mute:1", "user": {"user_id": OWNER_ID}}, api))

    assert logged and logged[0][1] == audit.ACTION_QUIET_ON


def test_mute_off_clears(monkeypatch, fake_redis):
    _setup(monkeypatch)
    cleared = []
    monkeypatch.setattr(mod, "set_mute", lambda uid, cid, hours: None)
    monkeypatch.setattr(mod, "clear_mute", lambda uid, cid: cleared.append((uid, cid)))
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-4")

    _run(mod.on_callback({"payload": "mod_mute:0", "user": {"user_id": OWNER_ID}}, api))

    assert cleared == [(OWNER_ID, CHANNEL_ID)]


def test_mute_screen_shows_state(monkeypatch, fake_redis):
    _setup(monkeypatch)
    until = datetime.now() + timedelta(hours=2)
    monkeypatch.setattr(mod, "get_mute_until", lambda uid, cid=None: until)
    monkeypatch.setattr(mod, "is_muted", lambda uid, cid=None: True)
    monkeypatch.setattr(notify, "get_mute_until", lambda uid, cid=None: until)
    monkeypatch.setattr(notify, "is_muted", lambda uid, cid=None: True)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-5")

    _run(mod.on_callback({"payload": "mod_notify", "user": {"user_id": OWNER_ID}}, api))

    text = api.update_message.await_args.args[1]
    assert "Тихий режим до" in text
    payloads = {b["payload"] for r in api.update_message.await_args.kwargs["attachments"][0]
                ["payload"]["buttons"] for b in r}
    assert "mod_mute:0" in payloads


# ==================== Тихий режим админа ====================

def test_admin_mute_is_silent(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    muted = []
    monkeypatch.setattr(admin, "set_mute", lambda uid, cid, hours: muted.append((uid, cid, hours)))
    monkeypatch.setattr(admin, "is_muted", lambda uid, cid=None: True)
    monkeypatch.setattr(notify, "get_mute_until", lambda uid, cid=None: datetime(2026, 10, 1, 20, 0))
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: None)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-1")

    _run(admin.on_callback({"payload": "admin_mute:24", "user": {"user_id": ADMIN_USER_ID}}, api))

    assert muted == [(ADMIN_USER_ID, None, 24)]
    api.send_message.assert_not_awaited()  # никого не уведомляем


def test_admin_can_turn_notifications_back_on(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    cleared = []
    monkeypatch.setattr(admin, "clear_mute", lambda uid, cid: cleared.append((uid, cid)))
    monkeypatch.setattr(admin, "is_muted", lambda uid, cid=None: False)
    monkeypatch.setattr(notify, "get_mute_until", lambda uid, cid=None: None)
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: None)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-2")

    _run(admin.on_callback({"payload": "admin_mute:0", "user": {"user_id": ADMIN_USER_ID}}, api))

    assert cleared == [(ADMIN_USER_ID, None)]
