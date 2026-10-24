"""Статистика панели владельца: доходы и выплаты видны всегда, включая нули,
и «Назад» из журнала канала возвращает в панель.
"""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import handlers.moderator as moderator
from utils import fsm

UID = 808
CHANNEL = -100


def _run(coro):
    return asyncio.run(coro)


def _env(monkeypatch, *, owner=True, accrued="0", paid="0", payouts=0):
    monkeypatch.setattr(moderator, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL, "title": "Барахолка", "city": "Геленджик",
         "is_paused": False},
    ])
    monkeypatch.setattr(moderator, "is_moderator_of", lambda uid, cid: True)
    monkeypatch.setattr(moderator, "is_channel_owner", lambda uid, cid: owner)
    monkeypatch.setattr(moderator, "is_channel_owner_anywhere", lambda uid: owner)
    monkeypatch.setattr(moderator, "get_stats_for_channel", lambda cid: {
        "pending": 0, "active": 0, "sold": 0, "rejected": 0,
    })
    monkeypatch.setattr(moderator, "get_channel_accrual", lambda cid: {
        "accrued": Decimal(accrued), "payments_count": 0,
        "owner_share_percent": 50, "owner_tax_percent": 6, "title": "Барахолка",
        "city": "Геленджик",
    })
    monkeypatch.setattr(moderator, "get_channel_payout_totals",
                        lambda cid: {"paid": Decimal(paid), "count": payouts})
    monkeypatch.setattr(moderator, "_render_channel_card", AsyncMock())
    monkeypatch.setattr(moderator, "_render_panel", AsyncMock())


def _open_stats(monkeypatch, fake_redis):
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    _run(moderator.on_callback({"payload": "mod_stats", "user": {"user_id": UID}}, api))
    call = api.update_message.await_args
    return call.kwargs.get("text") or call.args[1]


# ==================== Доходы и выплаты ====================

def test_owner_statistics_shows_zero_income_block(monkeypatch, fake_redis):
    """Даже без платных услуг блок должен быть — с нулями, а не пустое место."""
    _env(monkeypatch, accrued="0", paid="0", payouts=0)

    text = _open_stats(monkeypatch, fake_redis)

    assert "💰 Доходы и выплаты" in text
    assert "Начислено (не выплачено): 0 ₽" in text
    assert "К выплате: 0 ₽" in text
    assert "Выплачено всего: 0 ₽ (выплат: 0)" in text
    assert "цифры нулевые" in text


def test_owner_statistics_shows_tax_and_share(monkeypatch, fake_redis):
    _env(monkeypatch, accrued="1000", paid="470", payouts=1)

    text = _open_stats(monkeypatch, fake_redis)

    assert "Начислено (не выплачено): 1 000 ₽" in text or "1\u00a0000 ₽" in text
    assert "Налог 6%" in text
    assert "→ база 940" in text
    assert "К выплате: 470" in text
    assert "доля 50%" in text
    assert "Выплачено всего: 470" in text
    assert "выплат: 1" in text


def test_moderator_does_not_see_income_block(monkeypatch, fake_redis):
    """Деньги канала — не дело наёмного модератора."""
    _env(monkeypatch, owner=False)

    text = _open_stats(monkeypatch, fake_redis)

    assert "💰 Доходы и выплаты" not in text


# ==================== Журнал: назад в панель ====================

def test_journal_back_returns_to_channel_card(monkeypatch, fake_redis):
    """Журнал открывается из «Моего канала» — туда и возвращаемся."""
    _env(monkeypatch)
    monkeypatch.setattr(moderator, "get_channel_audit", lambda cid, limit=10: [
        {"created_at": None, "user_id": 1, "action": "test", "details": ""},
    ])
    monkeypatch.setattr(moderator.audit, "format_log", lambda rows: "записи")
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-2")

    _run(moderator.on_callback({"payload": "mod_audit", "user": {"user_id": UID}}, api))

    keyboard = api.update_message.await_args.kwargs["attachments"][0]
    payloads = [b["payload"] for row in keyboard["payload"]["buttons"] for b in row]
    assert payloads == ["mod_channel"]


def test_journal_back_button_opens_channel_card(monkeypatch, fake_redis):
    _env(monkeypatch)
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-3")

    _run(moderator.on_callback({"payload": "mod_channel", "user": {"user_id": UID}}, api))

    moderator._render_channel_card.assert_awaited_once()
