"""«Назад» из статистики панели: на уровень выше, в панель, а не в «Мой канал».

С живого теста: владелец открыл «📊 Статистика» и по «Назад» попадал в «Мой канал» —
экран с кнопками настроек канала, хотя статистика сама лежит на верхнем уровне панели.
Причина: у экрана стояла общая кнопка `back`, а обработчик `back` в панели всегда
возвращает карточку канала.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.moderator as moderator
from utils import fsm

UID = 4242
CHANNEL = -100


def _run(coro):
    return asyncio.run(coro)


def _env(monkeypatch):
    monkeypatch.setattr(moderator, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL, "title": "Барахолка", "city": "Геленджик",
         "is_paused": False},
    ])
    monkeypatch.setattr(moderator, "is_moderator_of", lambda uid, cid: True)
    monkeypatch.setattr(moderator, "is_channel_owner", lambda uid, cid: True)
    monkeypatch.setattr(moderator, "is_channel_owner_anywhere", lambda uid: True)
    monkeypatch.setattr(moderator, "get_stats_for_channel", lambda cid: {
        "pending": 1, "active": 2, "sold": 3, "rejected": 4,
    })
    monkeypatch.setattr(moderator, "_render_channel_card", AsyncMock())
    monkeypatch.setattr(moderator, "_render_panel", AsyncMock())


def _labels(kb) -> list[str]:
    return [button["text"] for row in kb["payload"]["buttons"] for button in row]


def _payloads(kb) -> list[str]:
    return [button["payload"] for row in kb["payload"]["buttons"] for button in row]


def test_stats_back_goes_to_panel(monkeypatch, fake_redis):
    _env(monkeypatch)
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(moderator.on_callback(
        {"payload": "mod_stats", "user": {"user_id": UID}}, api
    ))

    keyboard = api.update_message.await_args.kwargs["attachments"][0]
    assert _payloads(keyboard) == ["mod_menu"], "назад — в панель, не в карточку канала"
    assert "Назад" in _labels(keyboard)[0]


def test_stats_back_does_not_open_channel_card(monkeypatch, fake_redis):
    """Обработчик `back` тут не используется: иначе панель проваливается вглубь."""
    _env(monkeypatch)
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-2")

    _run(moderator.on_callback(
        {"payload": "mod_stats", "user": {"user_id": UID}}, api
    ))
    keyboard = api.update_message.await_args.kwargs["attachments"][0]

    assert "back" not in _payloads(keyboard)
    moderator._render_channel_card.assert_not_awaited()


def test_old_back_on_other_screens_still_goes_to_channel(monkeypatch, fake_redis):
    """Вложенные экраны не тронуты: общий `back` по-прежнему ведёт в карточку канала."""
    _env(monkeypatch)
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-3")

    _run(moderator.on_callback({"payload": "back", "user": {"user_id": UID}}, api))

    moderator._render_channel_card.assert_awaited_once()
