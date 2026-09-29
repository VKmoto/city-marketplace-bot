"""Тесты роутера callback-ов и клавиатур (лимиты MAX)."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import handlers.router as router
from keyboards import (
    inline_kb, kb_main_menu, kb_admin_menu, kb_moderator_menu,
    kb_channels_admin, kb_moderators_admin, kb_categories_admin,
)
from utils import fsm
from utils.fsm import S


def _cb(payload, user_id=1):
    return {"payload": payload, "user": {"user_id": user_id}, "message": None}


def _run(coro):
    return asyncio.run(coro)


def _capture_handler_routes(monkeypatch, calls):
    """Подменяет import_module в router: каждый вызов фиксируется в calls."""

    def fake_import(name, *args, **kwargs):
        mod = MagicMock()
        mod.on_callback = AsyncMock(side_effect=lambda c, a: calls.append((name, c["payload"])))
        return mod

    monkeypatch.setattr(router, "import_module", fake_import)


def test_back_to_list_routes_to_buyer(monkeypatch):
    """Кнопка back_to_list из карточки покупателя должна попадать в buyer, не в seller."""
    calls = []
    _capture_handler_routes(monkeypatch, calls)
    _run(router.handle_callback(_cb("back_to_list"), api=None))
    assert calls and calls[0][0] == "handlers.buyer"


def test_admin_back_routes_by_state(monkeypatch):
    """back в состоянии админа должен попадать в admin-модуль."""
    calls = []
    _capture_handler_routes(monkeypatch, calls)
    fsm.set_state(1, S.ADMIN_CAT_ADD)
    _run(router.handle_callback(_cb("back"), api=None))
    assert calls and calls[0][0] == "handlers.admin"
    fsm.clear(1)


def test_moderator_back_routes_by_state(monkeypatch):
    calls = []
    _capture_handler_routes(monkeypatch, calls)
    fsm.set_state(1, S.MOD_PAUSE_REASON)
    _run(router.handle_callback(_cb("back"), api=None))
    assert calls and calls[0][0] == "handlers.moderator"
    fsm.clear(1)


def test_seller_payload_routes_to_seller(monkeypatch):
    calls = []
    _capture_handler_routes(monkeypatch, calls)
    _run(router.handle_callback(_cb("seller_start"), api=None))
    assert calls and calls[0][0] == "handlers.seller"


def test_modq_routes_to_moderator(monkeypatch):
    calls = []
    _capture_handler_routes(monkeypatch, calls)
    _run(router.handle_callback(_cb("modq_open"), api=None))
    assert calls and calls[0][0] == "handlers.moderator"


def test_unknown_payload_ignored(monkeypatch):
    calls = []
    _capture_handler_routes(monkeypatch, calls)
    _run(router.handle_callback(_cb("totally_unknown"), api=None))
    assert calls == []


# ==================== Клавиатуры: лимиты MAX ====================

def _check_limits(kb):
    assert kb["type"] == "inline_keyboard"
    buttons = kb["payload"]["buttons"]
    assert len(buttons) <= 30
    for row in buttons:
        assert len(row) <= 7
    total = sum(len(r) for r in buttons)
    assert total <= 210
    for row in buttons:
        for btn in row:
            assert set(btn.keys()) >= {"type", "text", "payload"}


def test_main_menu_limits():
    _check_limits(kb_main_menu())


def test_admin_menu_limits():
    _check_limits(kb_admin_menu())


def test_moderator_menu_limits():
    _check_limits(kb_moderator_menu())


def test_many_channels_within_limits():
    channels = [{"title": f"Канал {i}", "channel_id": i} for i in range(50)]
    _check_limits(kb_channels_admin(channels))


def test_many_moderators_within_limits():
    mods = [
        {"username": f"user{i}", "user_id": i, "channel_title": "Канал", "channel_id": 1}
        for i in range(80)
    ]
    _check_limits(kb_moderators_admin(mods))


def test_many_categories_within_limits():
    cats = [{"name": f"Категория {i}", "category_id": i, "emoji": None} for i in range(100)]
    _check_limits(kb_categories_admin(cats))


def test_inline_kb_structure():
    kb = inline_kb([[("Текст", "payload")], [("A", "a"), ("B", "b")]])
    assert kb["payload"]["buttons"] == [
        [{"type": "callback", "text": "Текст", "payload": "payload"}],
        [
            {"type": "callback", "text": "A", "payload": "a"},
            {"type": "callback", "text": "B", "payload": "b"},
        ],
    ]
