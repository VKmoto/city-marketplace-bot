"""Страница возврата после оплаты: успех ведёт в «Мои объявления» мини-приложения."""
import asyncio
from unittest.mock import AsyncMock

import bot


def _run(coro):
    return asyncio.run(coro)


class _Request:
    def __init__(self, result: str, api):
        self.match_info = {"result": result}
        self.app = {"max_api": api}


def test_success_page_opens_the_miniapp():
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    response = _run(bot.handle_pay_result(_Request("success", api)))

    html = response.text
    assert "startapp=mine" in html, "возвращаем в «Мои объявления», а не в чат"
    assert "Мои объявления" in html


def test_success_page_keeps_bot_link_as_backup():
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    html = _run(bot.handle_pay_result(_Request("success", api))).text

    assert "https://max.ru/se1_bot" in html, "бот остаётся запасным путём"


def test_fail_page_keeps_bot_button():
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    html = _run(bot.handle_pay_result(_Request("fail", api))).text

    assert "https://max.ru/se1_bot" in html
    assert "startapp=mine" not in html


def test_success_page_without_username_says_so():
    api = AsyncMock()
    api.get_username.return_value = ""

    html = _run(bot.handle_pay_result(_Request("success", api))).text

    assert "Вернитесь в приложение MAX вручную" in html
