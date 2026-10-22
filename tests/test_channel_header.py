"""Шапка канала: кнопки ведут в бота, а не присылают колбэк."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
from config import ADMIN_USER_ID
from keyboards import kb_channel_header
from utils import fsm


def _run(coro):
    return asyncio.run(coro)


def _buttons(kb):
    return kb["payload"]["buttons"]


def _api():
    api = AsyncMock()
    api.bot_link.return_value = "https://max.ru/se13998976_bot"
    api.publish_channel_header.return_value = {"message": {"body": {"mid": "h-1"}}}
    api.pin_message.return_value = {"success": True}
    api.send_message.return_value = {"message": {"body": {"mid": "w-1"}}}
    api.update_message.return_value = True
    return api


# ==================== Клавиатура шапки ====================

def test_header_buttons_are_links_to_bot():
    kb = kb_channel_header("https://max.ru/se13998976_bot")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "link"
    assert buttons[0][0]["url"] == "https://max.ru/se13998976_bot"
    assert buttons[1][0]["url"] == "https://max.ru/se13998976_bot"


def test_header_falls_back_to_callbacks_without_link():
    kb = kb_channel_header("")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "callback"
    assert buttons[0][0]["payload"] == "seller_start"


# ==================== Обновление шапки ====================

def test_republish_header_publishes_and_pins(fake_redis):
    api = _api()
    fsm.clear(ADMIN_USER_ID)

    _run(admin._republish_header(api, ADMIN_USER_ID, "m-1", 42))

    api.publish_channel_header.assert_awaited_once()
    kb = api.publish_channel_header.await_args.args[1]
    assert _buttons(kb)[0][0]["type"] == "link", "в шапке должны быть ссылки"
    api.pin_message.assert_awaited_once_with(42, "h-1", notify=False)
    text = api.send_message.await_args.kwargs["text"]
    assert "Шапка обновлена" in text
    assert api.send_message.await_args.kwargs.get("attachments") is None


def test_republish_header_without_pin_reports_problem(fake_redis):
    api = _api()
    api.pin_message.return_value = {"error": "http_403"}
    fsm.clear(ADMIN_USER_ID)

    _run(admin._republish_header(api, ADMIN_USER_ID, "m-1", 42))

    assert "закрепить не удалось" in api.send_message.await_args.kwargs["text"]


def test_republish_header_handles_publish_error(fake_redis):
    api = _api()
    api.publish_channel_header.return_value = {"error": "http_403"}
    fsm.clear(ADMIN_USER_ID)

    _run(admin._republish_header(api, ADMIN_USER_ID, "m-1", 42))

    text = api.send_message.await_args.kwargs["text"]
    assert "не удалось" in text
    api.pin_message.assert_not_awaited()


def test_channel_card_has_header_button():
    from keyboards import kb_channel_card

    payloads = [
        b["payload"] for row in _buttons(kb_channel_card(7, False)) for b in row
    ]
    assert "admin_ch_header:7" in payloads
