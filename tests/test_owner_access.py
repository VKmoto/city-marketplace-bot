"""Доступ владельца канала к панели и её название.

История: назначили владельца, он зашёл в панель, вернулся в главное меню — и кнопки
панели там не было. Причина: владелец не попадает в таблицу `moderators`
(он хранится в `channels.owner_user_id`), а главное меню проверяло только её.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.menu as menu
import handlers.moderator as moderator
import models
from keyboards import kb_main_menu
from utils import fsm

UID = 777


def _run(coro):
    return asyncio.run(coro)


class _Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((" ".join(str(sql).split()), params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class _Ctx:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *exc):
        return False


# ==================== Кнопка в главном меню ====================

def test_menu_shows_panel_for_channel_owner(monkeypatch):
    """Владелец канала — не строка в moderators, но панель ему положена."""
    cur = _Cursor([{"?column?": 1}])
    monkeypatch.setattr(models, "db_cursor", lambda: _Ctx(cur))

    assert models.user_is_moderator(UID) is True
    sql, params = cur.sql[0]
    assert "channels" in sql and "owner_user_id" in sql, sql
    assert params == (UID, UID)


def test_menu_button_says_owner_for_owner():
    owner_kb = kb_main_menu(is_moderator=True, is_owner=True)
    labels = [b["text"] for row in owner_kb["payload"]["buttons"] for b in row]
    assert "👑 Панель владельца" in labels
    assert "🛡 Панель модератора" not in labels


def test_menu_button_says_moderator_for_moderator():
    mod_kb = kb_main_menu(is_moderator=True, is_owner=False)
    labels = [b["text"] for row in mod_kb["payload"]["buttons"] for b in row]
    assert "🛡 Панель модератора" in labels


def test_menu_has_no_panel_for_regular_user():
    kb = kb_main_menu()
    labels = [b["text"] for row in kb["payload"]["buttons"] for b in row]
    assert not any("Панель" in text for text in labels)


def test_roles_detect_owner(monkeypatch):
    monkeypatch.setattr(menu, "is_admin", lambda uid: False)
    monkeypatch.setattr(menu, "user_is_moderator", lambda uid: True)
    monkeypatch.setattr(menu, "user_is_channel_owner", lambda uid: True)

    assert menu._roles(UID) == (False, True, True)


# ==================== Название панели ====================

def test_panel_title_for_owner(monkeypatch):
    monkeypatch.setattr(moderator, "is_channel_owner_anywhere", lambda uid: True)

    assert moderator._crumb(UID) == moderator.OWNER_CRUMB


def test_panel_title_for_moderator(monkeypatch):
    monkeypatch.setattr(moderator, "is_channel_owner_anywhere", lambda uid: False)

    assert moderator._crumb(UID) == moderator.MOD_CRUMB


def test_panel_text_uses_passed_title():
    text = moderator._panel_text(
        [{"channel_id": -100, "title": "Барахолка", "city": "Геленджик"}],
        -100, moderator.OWNER_CRUMB,
    )

    assert text.startswith(moderator.OWNER_CRUMB)
    assert "Барахолка" in text


# ==================== Уведомление при назначении ====================

def test_new_owner_notification_button_says_owner(monkeypatch):
    monkeypatch.setattr(admin, "WEBHOOK_URL", "https://example.amvera.tech")
    monkeypatch.setattr(admin, "get_channel", lambda cid: {"title": "Барахолка"})
    sent = []

    async def fake_service(api_, uid, text, keyboard=None, **_):
        sent.append(keyboard)
        return True

    monkeypatch.setattr(admin.notify, "send_service", fake_service)

    assert _run(admin._notify_new_owner(AsyncMock(), UID, -100)) is True
    labels = [b["text"] for row in sent[0]["payload"]["buttons"] for b in row]
    assert "👑 Открыть панель владельца" in labels


def test_new_owner_notification_reports_failure(monkeypatch):
    monkeypatch.setattr(admin, "get_channel", lambda cid: {"title": "Барахолка"})

    async def failed_service(api_, uid, text, keyboard=None, **_):
        return False

    monkeypatch.setattr(admin.notify, "send_service", failed_service)

    assert _run(admin._notify_new_owner(AsyncMock(), UID, -100)) is False


def test_admin_is_told_when_owner_was_not_notified(monkeypatch, fake_redis):
    """Молчаливого назначения быть не должно: админ должен знать, что человек не в курсе."""
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_channel", lambda cid: {
        "channel_id": -100, "title": "Барахолка", "city": "Геленджик",
        "is_paused": False, "owner_user_id": UID, "is_active": True,
    })
    monkeypatch.setattr(admin, "set_channel_owner", lambda cid, oid: None)
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: None)

    async def not_delivered(api_, owner_id, channel_id):
        return False

    monkeypatch.setattr(admin, "_notify_new_owner", not_delivered)

    warnings = []

    async def fake_warning(api_, uid, text):
        warnings.append((uid, text))
        return True

    monkeypatch.setattr(admin.notify, "send_warning", fake_warning)
    monkeypatch.setattr(admin, "_render_channel_card", AsyncMock())
    api = AsyncMock()
    fsm.clear(1)

    _run(admin._assign_owner(1, api, "m-1", -100, UID))

    assert warnings, "админ должен увидеть предупреждение"
    assert "не ушло" in warnings[0][1]
    assert "Начать" in warnings[0][1], "подсказка, что делать"
