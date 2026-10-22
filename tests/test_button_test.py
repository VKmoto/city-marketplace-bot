"""Диагностика кнопок: бот сам перебирает варианты клавиатур."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
from config import ADMIN_USER_ID
from utils import fsm


def _run(coro):
    return asyncio.run(coro)


def test_button_test_collects_results(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "get_any_listing_photo", lambda: None)
    api = AsyncMock()
    api.get_username.return_value = "city_bot"
    api.delete_message.return_value = True
    # первый вариант MAX отклоняет, остальные принимает
    api.send_message.side_effect = [
        {"error": "Must have only http/https links format in buttons"},
        {"message": {"body": {"mid": "1"}}},
        {"message": {"body": {"mid": "2"}}},
        {"message": {"body": {"mid": "3"}}},
        {"message": {"body": {"mid": "4"}}},
    ]
    fsm.clear(ADMIN_USER_ID)

    _run(admin._run_button_test(api, ADMIN_USER_ID, channel_id=None))

    text = api.send_message.await_args_list[-1].kwargs["text"]
    assert "🧪 Проверка кнопок" in text
    assert "❌ ссылка на бота" in text
    assert "✅ только колбэк" in text


def test_button_test_uses_channel_when_given(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "get_any_listing_photo", lambda: None)
    api = AsyncMock()
    api.get_username.return_value = "city_bot"
    api.delete_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": "9"}}}
    fsm.clear(ADMIN_USER_ID)

    _run(admin._run_button_test(api, ADMIN_USER_ID, channel_id=-100))

    first = api.send_message.await_args_list[0].kwargs
    assert first["chat_id"] == -100, "тест должен идти в канал"


def test_button_test_survives_exceptions(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "get_any_listing_photo", lambda: None)
    api = AsyncMock()
    api.get_username.return_value = "city_bot"
    api.send_message.side_effect = RuntimeError("network")
    fsm.clear(ADMIN_USER_ID)

    _run(admin._run_button_test(api, ADMIN_USER_ID))

    assert "исключение" in api.send_message.await_args_list[-1].kwargs["text"]
