"""Тесты: владелец канала, назначаемые им модераторы и разграничение настроек канала."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.moderator as mod
from config import ADMIN_USER_ID
from keyboards import kb_channel_moderators, kb_moderator_channel, kb_moderator_menu
from utils import fsm

CHANNELS = [
    {"channel_id": 10, "title": "Барахолка Москва", "city": "Москва", "is_paused": False},
]
OWNER_ID = 100
MODERATOR_ID = 200
TARGET_ID = 300


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb) -> set:
    """Payload кнопок; у кнопок-ссылок payload нет — берём url."""
    return {
        btn.get("payload") or btn.get("url")
        for row in kb["payload"]["buttons"] for btn in row
    }


def _setup_channel(monkeypatch, owner_id=OWNER_ID, moderators=None):
    """Владелец — owner_id, один назначенный модератор, доступ у обоих."""
    monkeypatch.setattr(mod, "get_moderator_channels", lambda uid: list(CHANNELS))
    monkeypatch.setattr(mod, "is_moderator_of", lambda uid, cid: uid in (OWNER_ID, MODERATOR_ID))
    monkeypatch.setattr(mod, "is_channel_owner", lambda uid, cid: uid == owner_id)
    monkeypatch.setattr(
        mod, "get_channel_moderators",
        lambda cid: {
            "owner_user_id": owner_id,
            "owner_username": "Владимир",
            "moderators": moderators if moderators is not None
            else [{"user_id": MODERATOR_ID, "username": "mod1"}],
        },
    )
    monkeypatch.setattr(mod, "get_channel", lambda cid: dict(CHANNELS[0]))
    monkeypatch.setattr(mod, "get_stats_for_channel", lambda cid: {
        "pending": 0, "active": 0, "sold": 0, "rejected": 0,
    })


# ==================== Клавиатуры ====================

def test_channel_card_hides_settings_from_plain_moderator():
    owner_kb = _payloads(kb_moderator_channel(is_owner=True))
    mod_kb = _payloads(kb_moderator_channel(is_owner=False))
    assert {"mod_channel_pause", "mod_channel_rename", "mod_channel_leave"} <= owner_kb
    assert not ({"mod_channel_pause", "mod_channel_rename", "mod_channel_leave"} & mod_kb)


def test_team_button_only_for_owner():
    assert "mod_team" in _payloads(kb_moderator_menu(is_owner=True))
    assert "mod_team" not in _payloads(kb_moderator_menu(is_owner=False))


def test_owner_panel_has_permanent_guide_link(monkeypatch):
    """У владельца канала под рукой постоянная инструкция — ссылкой в меню."""
    import keyboards as kb_module

    monkeypatch.setattr(kb_module, "WEBHOOK_URL", "https://example.amvera.tech")
    owner_kb = kb_moderator_menu(is_owner=True)
    urls = {
        btn.get("url") for row in owner_kb["payload"]["buttons"] for btn in row
    }
    assert "https://example.amvera.tech/guide" in urls
    assert "https://example.amvera.tech/moderator-guide" in urls, "владелец тоже модерирует"

    mod_kb = kb_moderator_menu(is_owner=False)
    mod_urls = {
        btn.get("url") for row in mod_kb["payload"]["buttons"] for btn in row
    }
    assert "https://example.amvera.tech/moderator-guide" in mod_urls, "памятка — всем"
    assert "https://example.amvera.tech/guide" not in mod_urls, "гайд владельца — только владельцу"


def test_team_keyboard_lists_moderators():
    kb = kb_channel_moderators([{"user_id": MODERATOR_ID, "username": "mod1"}])
    payloads = _payloads(kb)
    assert "mod_team_add" in payloads
    assert f"mod_team_del:{MODERATOR_ID}" in payloads


# ==================== Доступ к управлению модераторами ====================

def test_owner_sees_team_screen(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-1")
    _run(mod.on_callback({"payload": "mod_team", "user": {"user_id": OWNER_ID}}, api))
    text = api.update_message.await_args.args[1]
    assert "Владелец: Владимир" in text
    assert "Назначенных модераторов: 1" in text


def test_plain_moderator_cannot_open_team(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    api = AsyncMock()
    fsm.clear(MODERATOR_ID)
    fsm.set_msg_id(MODERATOR_ID, "m-2")
    _run(mod.on_callback({"payload": "mod_team", "user": {"user_id": MODERATOR_ID}}, api))
    text = api.send_message.await_args.kwargs["text"]
    assert "только владельцу" in text


def test_plain_moderator_cannot_pause_channel(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    api = AsyncMock()
    fsm.clear(MODERATOR_ID)
    fsm.set_msg_id(MODERATOR_ID, "m-3")
    _run(mod.on_callback({"payload": "mod_channel_pause", "user": {"user_id": MODERATOR_ID}}, api))
    assert fsm.get_state(MODERATOR_ID)[0] != mod.S.MOD_PAUSE_REASON


def test_plain_moderator_cannot_end_cooperation(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    called = []

    async def fake_leave(*args, **kwargs):
        called.append(args)

    monkeypatch.setattr(mod, "_leave_cooperation", fake_leave)
    api = AsyncMock()
    fsm.clear(MODERATOR_ID)
    fsm.set_msg_id(MODERATOR_ID, "m-4")
    _run(mod.on_callback({"payload": "mod_leave_confirm", "user": {"user_id": MODERATOR_ID}}, api))
    assert called == []


def test_owner_can_start_leaving(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    called = []

    async def fake_leave(*args, **kwargs):
        called.append(args)

    monkeypatch.setattr(mod, "_leave_cooperation", fake_leave)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-5")
    _run(mod.on_callback({"payload": "mod_leave_confirm", "user": {"user_id": OWNER_ID}}, api))
    assert len(called) == 1


# ==================== Назначение и снятие модераторов ====================

def test_owner_adds_moderator(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    added = []
    monkeypatch.setattr(mod, "assign_moderator", lambda uid, cid: added.append((uid, cid)))
    monkeypatch.setattr(mod, "get_user", lambda uid: {"user_id": uid})
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-6")
    fsm.set_state(OWNER_ID, mod.S.MOD_TEAM_ADD)
    fsm.update_data(OWNER_ID, mod_channel_id=10)

    _run(mod.on_message({"sender": {"user_id": OWNER_ID}, "body": {"text": str(TARGET_ID)}}, api))

    assert added == [(TARGET_ID, 10)]
    assert api.send_message.await_args.kwargs["user_id"] == TARGET_ID
    assert fsm.get_state(OWNER_ID)[0] == mod.S.IDLE


def test_adding_unknown_user_is_rejected(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    added = []
    monkeypatch.setattr(mod, "assign_moderator", lambda uid, cid: added.append((uid, cid)))
    monkeypatch.setattr(mod, "get_user", lambda uid: None)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-7")
    fsm.set_state(OWNER_ID, mod.S.MOD_TEAM_ADD)
    fsm.update_data(OWNER_ID, mod_channel_id=10)

    _run(mod.on_message({"sender": {"user_id": OWNER_ID}, "body": {"text": str(TARGET_ID)}}, api))

    assert added == []
    assert "не открывал бота" in api.update_message.await_args.args[1]


def test_plain_moderator_cannot_add_moderator(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    added = []
    monkeypatch.setattr(mod, "assign_moderator", lambda uid, cid: added.append(uid))
    monkeypatch.setattr(mod, "get_user", lambda uid: {"user_id": uid})
    api = AsyncMock()
    fsm.clear(MODERATOR_ID)
    fsm.set_msg_id(MODERATOR_ID, "m-8")
    fsm.set_state(MODERATOR_ID, mod.S.MOD_TEAM_ADD)
    fsm.update_data(MODERATOR_ID, mod_channel_id=10)

    _run(mod.on_message({"sender": {"user_id": MODERATOR_ID}, "body": {"text": str(TARGET_ID)}}, api))

    assert added == []


def test_owner_removes_moderator_and_it_is_notified(monkeypatch, fake_redis):
    _setup_channel(monkeypatch)
    removed = []
    monkeypatch.setattr(mod, "remove_moderator", lambda uid, cid: removed.append((uid, cid)) or True)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-9")
    _run(mod.on_callback(
        {"payload": f"mod_team_del:{MODERATOR_ID}", "user": {"user_id": OWNER_ID}}, api
    ))
    assert removed == [(MODERATOR_ID, 10)]
    assert api.send_message.await_args.kwargs["user_id"] == MODERATOR_ID


def test_channel_owner_cannot_be_removed(monkeypatch, fake_redis):
    """remove_moderator возвращает False для владельца — бот объясняет это."""
    _setup_channel(monkeypatch)
    monkeypatch.setattr(mod, "remove_moderator", lambda uid, cid: False)
    api = AsyncMock()
    fsm.clear(OWNER_ID)
    fsm.set_msg_id(OWNER_ID, "m-10")
    _run(mod.on_callback(
        {"payload": f"mod_team_del:{OWNER_ID}", "user": {"user_id": OWNER_ID}}, api
    ))
    assert "снять нельзя" in api.update_message.await_args.args[1]


# ==================== Админ назначает владельца канала ====================

def test_admin_opens_owner_picker(monkeypatch, fake_redis):
    """Владельца выбирают кнопкой из последних подключившихся: user_id не нужен."""
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    monkeypatch.setattr(admin, "get_channel", lambda cid: dict(CHANNELS[0]))
    monkeypatch.setattr(admin, "list_recent_users", lambda limit=10: [
        {"user_id": OWNER_ID, "username": "vladimir"},
    ])
    monkeypatch.setattr(admin, "count_users", lambda: 1)
    monkeypatch.setattr(admin, "get_user", lambda uid: {"user_id": uid, "username": "vladimir"})
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-1")

    _run(admin.on_callback(
        {"payload": "admin_ch_owner:10", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    text = api.update_message.await_args.args[1]
    assert "Кто владелец канала" in text
    kb = api.update_message.await_args.kwargs["attachments"][0]
    assert f"admin_owner_pick:10:{OWNER_ID}" in _payloads(kb)
    assert "admin_ch_owner_manual:10" in _payloads(kb)


def test_admin_can_still_type_owner_manually(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-1b")

    _run(admin.on_callback(
        {"payload": "admin_ch_owner_manual:10", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    assert fsm.get_state(ADMIN_USER_ID)[0] == admin.S.ADMIN_CH_OWNER
    assert "владельца канала" in api.update_message.await_args.args[1]


def test_adm_msg(monkeypatch, fake_redis):
    """/ admin вводит user_id владельца — он сохраняется и получает уведомление."""
    saved = []
    monkeypatch.setattr(admin, "set_channel_owner", lambda cid, uid: saved.append((cid, uid)))
    monkeypatch.setattr(admin, "get_channel", lambda cid: dict(CHANNELS[0]))
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-2")
    fsm.set_state(ADMIN_USER_ID, admin.S.ADMIN_CH_OWNER)
    fsm.update_data(ADMIN_USER_ID, channel_id=10)

    _run(admin.on_message(
        {"sender": {"user_id": ADMIN_USER_ID}, "body": {"text": str(OWNER_ID)}}, api
    ))

    assert saved == [(10, OWNER_ID)]
    assert api.send_message.await_args.kwargs["user_id"] == OWNER_ID


def test_admin_can_clear_owner(monkeypatch, fake_redis):
    saved = []
    monkeypatch.setattr(admin, "set_channel_owner", lambda cid, uid: saved.append((cid, uid)))
    monkeypatch.setattr(admin, "get_channel", lambda cid: dict(CHANNELS[0]))
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-3")
    fsm.set_state(ADMIN_USER_ID, admin.S.ADMIN_CH_OWNER)
    fsm.update_data(ADMIN_USER_ID, channel_id=10)

    _run(admin.on_message({"sender": {"user_id": ADMIN_USER_ID}, "body": {"text": "0"}}, api))

    assert saved == [(10, None)]
    api.send_message.assert_not_awaited()
