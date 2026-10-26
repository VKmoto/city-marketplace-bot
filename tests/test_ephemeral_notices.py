"""Все уведомления — эфемерные плашки, а не вечные сообщения.

Проверка по следам живого теста: уведомление о паузе канала осталось в чате навсегда,
потому что уходило прямым `send_message`. Такие же прямые отправки были в других
уведомлениях: авто-пауза после жалоб, снятие прав модератора, отказ от сотрудничества,
результаты модерации продавцу, блокировка пользователя.

Осознанно остаются обычными сообщениями:
- удаление персональных данных (нужно как подтверждение),
- сообщение продавцу со счётом и кнопкой «Оплатить» (это действие, а не плашка),
- уведомление владельцу о включённом тихом режиме (фиксируется по правилам канала),
- месячный отчёт админу (финансовый документ, его перечитывают).
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.moderator as moderator
from utils import fsm


def _run(coro):
    return asyncio.run(coro)


def _spy_warnings(monkeypatch, module):
    sent = []

    async def fake(api, user_id, text):
        sent.append((user_id, text))
        return True

    monkeypatch.setattr(module.notify, "send_warning", fake)
    return sent


def test_removed_moderator_notice_is_ephemeral(monkeypatch, fake_redis):
    sent = _spy_warnings(monkeypatch, moderator)
    monkeypatch.setattr(moderator, "get_chat_title", lambda cid: "Барахолка")
    api = AsyncMock()

    _run(moderator._notify_removed_moderator(api, 42, -100))

    assert sent == [(42, "Права модератора канала «Барахолка» сняты владельцем.")]
    api.send_message.assert_not_awaited()


def test_block_notice_is_ephemeral(monkeypatch, fake_redis):
    sent = _spy_warnings(monkeypatch, admin)
    api = AsyncMock()

    _run(admin._notify_user_blocked(api, 42, blocked=True, hidden=3))

    assert sent and sent[0][0] == 42
    assert "заблокировал" in sent[0][1]
    api.send_message.assert_not_awaited()


def test_listing_notice_to_seller_is_ephemeral(monkeypatch, fake_redis):
    sent = _spy_warnings(monkeypatch, admin)
    monkeypatch.setattr(admin, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": 42, "title": "Велосипед"
    })
    api = AsyncMock()

    _run(admin._notify_seller_about_listing(api, 7, "✅ Объявление возвращено в каталог."))

    assert sent and "Велосипед" in sent[0][1]
    api.send_message.assert_not_awaited()


def test_deletion_notice_stays_regular_message(monkeypatch, fake_redis):
    """Подтверждение удаления данных — не плашка: его нельзя терять."""
    import inspect

    source = inspect.getsource(admin)
    marker = source.find("Персональные данные, связанные")
    assert marker > 0
    before = source[:marker]
    assert "api.send_message(" in before[-400:], "уведомление об удалении остаётся сообщением"
