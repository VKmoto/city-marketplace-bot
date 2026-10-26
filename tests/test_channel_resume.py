"""Канал на паузе: кнопка должна снимать паузу, а не предлагать поставить её снова.

С живого теста: на карточке канала в состоянии «Пауза» была та же кнопка
«⏸ Поставить на паузу» — снять паузу было нечем, владелец оказывался заперт.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.moderator as moderator
from keyboards import kb_moderator_channel
from utils import fsm

UID = 5150
CHANNEL = -100


def _run(coro):
    return asyncio.run(coro)


def _labels(kb) -> list[str]:
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _payloads(kb) -> list[str]:
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


# ==================== Клавиатура ====================

def test_paused_channel_offers_resume():
    kb = kb_moderator_channel(is_owner=True, is_paused=True)

    assert "▶️ Снять с паузы" in _labels(kb)
    assert "mod_channel_resume" in _payloads(kb)
    assert "mod_channel_pause" not in _payloads(kb)


def test_active_channel_offers_pause():
    kb = kb_moderator_channel(is_owner=True, is_paused=False)

    assert "⏸ Поставить на паузу" in _labels(kb)
    assert "mod_channel_pause" in _payloads(kb)
    assert "mod_channel_resume" not in _payloads(kb)


def test_moderator_without_rights_has_neither_button():
    kb = kb_moderator_channel(is_owner=False, is_paused=True)

    assert "mod_channel_resume" not in _payloads(kb)
    assert "mod_channel_pause" not in _payloads(kb)


# ==================== Обработчик ====================

def _env(monkeypatch, *, paused: bool):
    monkeypatch.setattr(moderator, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL, "title": "Тестовый городок", "city": "Геленджик",
         "is_paused": paused, "is_active": True},
    ])
    monkeypatch.setattr(moderator, "is_moderator_of", lambda uid, cid: True)
    monkeypatch.setattr(moderator, "is_channel_owner", lambda uid, cid: True)
    monkeypatch.setattr(moderator, "is_channel_owner_anywhere", lambda uid: True)
    monkeypatch.setattr(moderator, "get_channel", lambda cid: {
        "channel_id": cid, "title": "Тестовый городок", "city": "Геленджик",
        "is_paused": paused, "pause_reason": "Уехал в отпуск" if paused else None,
        "is_active": True,
    })
    monkeypatch.setattr(moderator, "get_channel_placement_prices", lambda cid: [])
    monkeypatch.setattr(moderator, "log_action", lambda *a, **k: None)


def test_resume_clears_pause(monkeypatch, fake_redis):
    _env(monkeypatch, paused=True)
    state = {"paused": True}
    calls = []

    def pause(cid, paused, reason=None):
        calls.append((cid, paused, reason))
        state["paused"] = paused

    monkeypatch.setattr(moderator, "set_channel_paused", pause)
    monkeypatch.setattr(moderator, "get_channel", lambda cid: {
        "channel_id": cid, "title": "Тестовый городок", "city": "Геленджик",
        "is_paused": state["paused"], "pause_reason": "Уехал в отпуск",
        "is_active": True,
    })
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(moderator.on_callback(
        {"payload": "mod_channel_resume", "user": {"user_id": UID}}, api
    ))

    assert calls == [(CHANNEL, False, None)]
    keyboard = api.update_message.await_args.kwargs["attachments"][0]
    assert "mod_channel_pause" in _payloads(keyboard), "после снятия — снова «на паузу»"
    assert state["paused"] is False


def test_resume_denied_for_non_owner(monkeypatch, fake_redis):
    _env(monkeypatch, paused=True)
    monkeypatch.setattr(moderator, "is_channel_owner", lambda uid, cid: False)
    calls = []
    monkeypatch.setattr(
        moderator, "set_channel_paused",
        lambda cid, paused, reason=None: calls.append((cid, paused)),
    )
    monkeypatch.setattr(moderator, "_deny_owner", AsyncMock())
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-2")

    _run(moderator.on_callback(
        {"payload": "mod_channel_resume", "user": {"user_id": UID}}, api
    ))

    assert calls == []
    moderator._deny_owner.assert_awaited_once()
