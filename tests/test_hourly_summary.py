"""Часовая сводка админу: что это, когда приходит и как выключается.

Живое замечание владельца: в настройках была кнопка «Отчёт раз в час», которая только
показывала плашку «настройка фиксирована» — то есть пункт меню, не дающий ничего.
Заодно выяснилось, что сводку он ни разу не видел: она приходит только когда есть
о чём сообщить, а «тихая» (нули) — не чаще раза в сутки.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.menu as menu
import models
from keyboards import kb_settings
from utils import fsm
from utils import summary as summary_mod


def _run(coro):
    return asyncio.run(coro)


def _labels(kb) -> list[str]:
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _payloads(kb) -> list[str]:
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


# ==================== Кнопка показывает состояние ====================

def test_settings_shows_summary_state():
    assert "📊 Сводка раз в час: вкл" in _labels(kb_settings(True))
    assert "📊 Сводка раз в час: выкл" in _labels(kb_settings(False))


def test_settings_has_show_now_button():
    assert "admin_summary_now" in _payloads(kb_settings(True))


def test_toggle_turns_summary_off(monkeypatch, fake_redis):
    saved = []
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_hourly_summary", lambda uid: True)
    monkeypatch.setattr(admin, "set_hourly_summary",
                        lambda uid, enabled: saved.append(enabled))
    monkeypatch.setattr(admin, "_render_settings", AsyncMock())
    warning = []

    async def fake_notify(uid, api, msg_id, text, screen, kb):
        warning.append(text)

    monkeypatch.setattr(menu, "notify_and_render", fake_notify)
    api = AsyncMock()
    fsm.clear(1)

    _run(admin.on_callback(
        {"payload": "admin_set_summary", "user": {"user_id": 1}}, api
    ))

    assert saved == [False]
    assert "выключена" in warning[0]


def test_toggle_turns_summary_on(monkeypatch, fake_redis):
    saved = []
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_hourly_summary", lambda uid: False)
    monkeypatch.setattr(admin, "set_hourly_summary",
                        lambda uid, enabled: saved.append(enabled))
    warning = []

    async def fake_notify(uid, api, msg_id, text, screen, kb):
        warning.append(text)

    monkeypatch.setattr(menu, "notify_and_render", fake_notify)
    api = AsyncMock()
    fsm.clear(1)

    _run(admin.on_callback(
        {"payload": "admin_set_summary", "user": {"user_id": 1}}, api
    ))

    assert saved == [True]
    assert "включена" in warning[0]


def test_settings_screen_reflects_db_state(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_hourly_summary", lambda uid: False)
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(1)
    fsm.set_msg_id(1, "m-1")

    _run(admin.on_callback({"payload": "admin_settings", "user": {"user_id": 1}}, api))

    keyboard = api.update_message.await_args.kwargs["attachments"][0]
    assert "📊 Сводка раз в час: выкл" in _labels(keyboard)


# ==================== «Показать сейчас» ====================

def test_show_now_sends_summary(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_hourly_summary", lambda uid: True)
    monkeypatch.setattr(summary_mod, "build_summary",
                        lambda: ("📊 Сводка за час:\n⏳ На модерации всего: 0", False))
    sent = []

    async def fake_notify(uid, api, msg_id, text, screen, kb):
        sent.append(text)

    monkeypatch.setattr(menu, "notify_and_render", fake_notify)
    api = AsyncMock()
    fsm.clear(1)

    _run(admin.on_callback(
        {"payload": "admin_summary_now", "user": {"user_id": 1}}, api
    ))

    assert sent and sent[0].startswith("📊 Сводка за час")


# ==================== Содержание сводки ====================

def test_summary_reports_queue_and_reports(monkeypatch):
    monkeypatch.setattr(models, "get_pending_count_all", lambda: 3)
    monkeypatch.setattr(models, "count_unreviewed_reports", lambda: 2)
    monkeypatch.setattr(models, "get_active_channels", lambda: [
        {"channel_id": -100, "title": "Барахолка"},
    ])
    monkeypatch.setattr(models, "get_pending_listings_count", lambda cid: 3)

    text, has_news = summary_mod.build_summary()

    assert "На модерации всего: 3" in text
    assert "Барахолка: 3" in text
    assert "Новых жалоб: 2" in text
    assert has_news is True


def test_summary_with_empty_queue(monkeypatch):
    monkeypatch.setattr(models, "get_pending_count_all", lambda: 0)
    monkeypatch.setattr(models, "count_unreviewed_reports", lambda: 0)
    monkeypatch.setattr(models, "get_active_channels", lambda: [])

    text, has_news = summary_mod.build_summary()

    assert "Очередь пуста" in text
    assert has_news is False


def test_quiet_summary_only_once_a_day():
    assert summary_mod.summary_is_due(True, 0.0, 0.0) is True
    assert summary_mod.summary_is_due(False, 0.0, 3600) is False
    assert summary_mod.summary_is_due(False, 0.0, 24 * 3600) is True
