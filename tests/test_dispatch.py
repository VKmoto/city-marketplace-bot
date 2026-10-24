"""Диспечер апдейтов: MAX присылает тип в поле update_type, а не ключом."""
import asyncio
from unittest.mock import AsyncMock

import bot as bot_module
import handlers.menu as menu
import handlers.router as router


def _run(coro):
    return asyncio.run(coro)


def _patch(monkeypatch):
    calls = []
    monkeypatch.setattr(menu, "on_bot_started", AsyncMock(
        side_effect=lambda upd, api: calls.append(("menu", upd.get("user")))
    ))
    monkeypatch.setattr(router, "handle_callback", AsyncMock(
        side_effect=lambda cb, api: calls.append(("callback", cb.get("payload")))
    ))
    monkeypatch.setattr(router, "handle_message", AsyncMock(
        side_effect=lambda msg, api: calls.append(("message", None))
    ))
    return calls


# ==================== Тип из update_type ====================

def test_bot_started_is_dispatched(monkeypatch):
    """Главный баг: ключа bot_started в апдейте нет, есть update_type."""
    calls = _patch(monkeypatch)

    _run(bot_module.dispatch_update(
        {"update_type": "bot_started", "timestamp": 1, "user": {"user_id": 1000000001}},
        None,
    ))

    assert calls == [("menu", {"user_id": 1000000001})]


def test_callback_is_dispatched_by_update_type(monkeypatch):
    calls = _patch(monkeypatch)

    _run(bot_module.dispatch_update(
        {"update_type": "message_callback", "callback": {"payload": "admin_open"}}, None
    ))

    assert calls == [("callback", "admin_open")]


def test_message_is_dispatched_by_update_type(monkeypatch):
    calls = _patch(monkeypatch)

    _run(bot_module.dispatch_update(
        {"update_type": "message_created", "message": {"body": {"text": "привет"}}}, None
    ))

    assert calls == [("message", None)]


# ==================== Совместимость ====================

def test_legacy_payloads_still_work(monkeypatch):
    calls = _patch(monkeypatch)

    _run(bot_module.dispatch_update({"bot_started": True, "user": {"user_id": 1}}, None))
    _run(bot_module.dispatch_update({"callback": {"payload": "menu"}}, None))
    _run(bot_module.dispatch_update({"message": {"body": {"text": "x"}}}, None))

    assert calls == [("menu", {"user_id": 1}), ("callback", "menu"), ("message", None)]


def test_unknown_update_is_logged_not_crashing(monkeypatch, caplog):
    _patch(monkeypatch)

    with caplog.at_level("INFO"):
        _run(bot_module.dispatch_update({"update_type": "user_added", "user": {"user_id": 1}}, None))

    assert "Апдейт без обработчика" in caplog.text
    assert "user_added" in caplog.text


# ==================== Тип для rate limit ====================

def test_update_kind_uses_update_type():
    assert bot_module._update_kind({"update_type": "bot_started"}) == "bot_started"
    assert bot_module._update_kind({"update_type": "message_created"}) == "message_created"
    assert bot_module._update_kind({}) == "other"


def test_bot_started_from_max_is_not_rate_limited(monkeypatch):
    """Раньше тип определялся как «other», и «Начать» попадал под лимит."""
    calls = _patch(monkeypatch)
    monkeypatch.setattr(bot_module, "is_rate_limited", lambda *a, **kw: True)

    _run(bot_module.process_update(
        None, {"update_type": "bot_started", "user": {"user_id": 5}}
    ))

    assert calls, "bot_started должен обрабатываться даже при исчерпанном лимите"
