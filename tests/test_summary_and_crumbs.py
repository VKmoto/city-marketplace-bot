"""Сводка «по делу» и хлебные крошки на экранах."""
import asyncio
from unittest.mock import AsyncMock

import bot as bot_module
import handlers.admin as admin
import handlers.moderator as moderator
import models
from config import ADMIN_USER_ID
from utils.common import breadcrumb


def _run(coro):
    return asyncio.run(coro)


# ==================== Сводка ====================

def _patch_summary(monkeypatch, pending_total, channels, reports):
    monkeypatch.setattr(models, "get_pending_count_all", lambda: pending_total)
    monkeypatch.setattr(models, "get_active_channels", lambda: channels)
    monkeypatch.setattr(
        models, "get_pending_listings_count",
        lambda ch_id: next((c["pending"] for c in channels if c["channel_id"] == ch_id), 0),
    )
    monkeypatch.setattr(models, "count_unreviewed_reports", lambda: reports)


def test_summary_uses_model_functions_without_arguments():
    """Страж: раньше сводка падала с TypeError — у функции был другой аргумент."""
    import inspect

    sig = inspect.signature(models.count_unreviewed_reports)
    required = [
        p for p in sig.parameters.values()
        if p.default is inspect.Parameter.empty
        and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    assert required == [], "count_unreviewed_reports должна вызываться без аргументов"


def test_summary_is_quiet_when_nothing_to_report(monkeypatch):
    _patch_summary(monkeypatch, 0, [], 0)

    text, has_news = bot_module._build_summary()

    assert has_news is False
    assert "Очередь пуста" in text
    assert "🚩" not in text, "отдельной строки про жалобы быть не должно"


def test_summary_reports_queue(monkeypatch):
    _patch_summary(
        monkeypatch, 3,
        [{"channel_id": 1, "title": "Барахолка", "pending": 3}],
        0,
    )

    text, has_news = bot_module._build_summary()

    assert has_news is True
    assert "На модерации всего: 3" in text
    assert "Барахолка: 3" in text


def test_summary_reports_complaints(monkeypatch):
    _patch_summary(monkeypatch, 0, [], 2)

    text, has_news = bot_module._build_summary()

    assert has_news is True, "жалобы — тоже повод написать"
    assert "Новых жалоб: 2" in text


def test_quiet_summary_not_more_than_once_a_day():
    now = 1_000_000.0
    assert bot_module._summary_is_due(False, now - 3600, now) is False, "час назад — рано"
    assert bot_module._summary_is_due(False, now - bot_module.QUIET_SUMMARY_INTERVAL, now) is True


def test_news_are_sent_every_hour():
    now = 1_000_000.0
    assert bot_module._summary_is_due(True, now, now) is True


# ==================== Хлебные крошки ====================

def test_breadcrumb_joins_and_skips_empty():
    assert breadcrumb("👑 Админ-панель", "📢 Каналы") == "👑 Админ-панель · 📢 Каналы"
    assert breadcrumb("A", None, "", "B") == "A · B"


def test_admin_channels_list_has_breadcrumb(monkeypatch):
    monkeypatch.setattr(admin, "get_all_channels_for_admin", lambda: [
        {"channel_id": 1, "title": "Барахолка", "city": "Москва", "is_paused": False},
    ])
    api = AsyncMock()

    _run(admin._render_channels(ADMIN_USER_ID, api, "m1"))

    text = api.update_message.await_args.args[1]
    assert text.startswith("👑 Админ-панель · 📢 Каналы")


def test_admin_channel_card_has_full_path(monkeypatch):
    monkeypatch.setattr(admin, "get_channel", lambda cid: {
        "channel_id": 1, "title": "Барахолка", "city": "Москва",
        "is_paused": False, "owner_user_id": None, "pause_reason": None,
    })
    api = AsyncMock()

    _run(admin._render_channel_card(ADMIN_USER_ID, api, "m1", 1))

    text = api.update_message.await_args.args[1]
    # В крошке — системное название («Москва»), а не имя канала в MAX («Барахолка»)
    assert "👑 Админ-панель · 📢 Каналы · Москва" in text
    assert "📣 Канал в MAX: Барахолка" in text


def test_admin_audit_screen_has_breadcrumb(monkeypatch):
    from datetime import datetime

    monkeypatch.setattr(admin, "get_audit_log", lambda limit=15: [{
        "action": "listing_approve", "actor_id": 1, "username": "Владимир",
        "entity": "listing", "entity_id": 7, "details": None,
        "created_at": datetime(2026, 10, 22, 10, 0),
    }])
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    api = AsyncMock()
    fsm = admin.fsm
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "m1")

    _run(admin.on_callback(
        {"payload": "admin_audit", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    text = api.update_message.await_args.args[1]
    assert text.startswith("👑 Админ-панель · 📜 Журнал действий")


def test_admin_audit_empty_state_is_a_warning(monkeypatch):
    """Пустой журнал — плашкой снизу, а не отдельным экраном (меньше ходьбы)."""
    monkeypatch.setattr(admin, "get_audit_log", lambda limit=15: [])
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    api = AsyncMock()
    fsm = admin.fsm
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "m1")

    _run(admin.on_callback(
        {"payload": "admin_audit", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    assert "пуст" in api.send_message.await_args.kwargs["text"]
    assert "admin_open" not in str(api.send_message.await_args.kwargs.get("attachments"))


def test_moderator_panel_has_breadcrumb():
    text = moderator._panel_text(
        [{"channel_id": 1, "title": "Барахолка", "city": "Москва", "is_paused": False}], 1
    )
    assert text.startswith("🛡 Панель модератора")
    assert "Барахолка" in text
