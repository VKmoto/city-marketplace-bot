"""Уведомление админу о паузе канала должно быть эфемерным.

С живого теста: «Канал «Тестовый городок» поставлен на паузу. Причина: Уехал в отпуск»
оставалось в чате навсегда — уведомление уходило обычным `send_message`, без регистрации
в сервисных сообщениях, поэтому чистить его было нечем.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.moderator as moderator
from utils import fsm

UID = 1010
ADMIN = 999
CHANNEL = -100


def _run(coro):
    return asyncio.run(coro)


def test_pause_reason_notifies_admin_ephemerally(monkeypatch, fake_redis):
    sent = []

    async def fake_warning(api, user_id, text):
        sent.append((user_id, text))
        return True

    monkeypatch.setattr(moderator.notify, "send_warning", fake_warning)
    monkeypatch.setattr(moderator, "ADMIN_USER_ID", ADMIN)
    monkeypatch.setattr(moderator, "is_channel_owner", lambda uid, cid: True)
    monkeypatch.setattr(moderator, "set_channel_paused", lambda cid, paused, reason=None: None)
    monkeypatch.setattr(moderator, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(moderator, "get_chat_title", lambda cid: "Тестовый городок")
    monkeypatch.setattr(moderator, "_render_channel_card", AsyncMock())
    monkeypatch.setattr(moderator, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL, "title": "Тестовый городок", "city": "Геленджик",
         "is_paused": False},
    ])

    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    fsm.clear(UID)
    fsm.set_state(UID, moderator.S.MOD_PAUSE_REASON)
    fsm.update_data(UID, channel_id=CHANNEL)
    fsm.set_msg_id(UID, "m-0")

    _run(moderator.on_message(
        {"sender": {"user_id": UID}, "body": {"text": "Уехал в отпуск"}}, api
    ))

    assert sent, "админ должен узнать о паузе"
    assert sent[0][0] == ADMIN
    assert "Уехал в отпуск" in sent[0][1]
    # Именно send_warning (эфемерная плашка), а не прямое сообщение
    api.send_message.assert_not_awaited()
