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


def test_fail_page_leads_back_to_the_app():
    """Неудача тоже возвращает в приложение — попробовать ещё раз, — а бот запасным."""
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    html = _run(bot.handle_pay_result(_Request("fail", api))).text

    assert "startapp=mine" in html
    assert "https://max.ru/se1_bot" in html
    assert "Оплата не завершена" in html


def test_pay_page_matches_the_miniapp_design():
    """Страница в палитре мини-приложения, а не отдельный «чужой» сайт."""
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    html = _run(bot.handle_pay_result(_Request("success", api))).text

    assert "#5b2bd6" in html, "фиолетовый primary мини-приложения"
    assert "#fff0f2" in html, "тёплая бумажная подложка"
    assert "Барахолка" in html, "тот же бренд, что в приложении"


def test_page_escapes_the_username():
    """username приходит из MAX — в разметку только экранированным."""
    api = AsyncMock()
    api.get_username.return_value = 'bad"name<script>'

    html = _run(bot.handle_pay_result(_Request("success", api))).text

    assert "<script>" not in html


def test_notification_path_answers_a_browser_check():
    """Открыли адрес уведомлений в браузере — видно, что он верный."""
    from types import SimpleNamespace

    response = _run(bot.handle_payment_probe(
        SimpleNamespace(match_info={"provider": "yookassa"})
    ))

    assert "Адрес уведомлений верный" in response.text
    assert "/payments/yookassa" in response.text


def test_post_to_root_warns_about_misconfiguration(caplog):
    """Уведомление на корень домена не должно проходить молча."""
    import logging
    from types import SimpleNamespace

    with caplog.at_level(logging.WARNING, logger="bot"):
        response = _run(bot.handle_root_post(SimpleNamespace(path="/")))

    assert response.status == 404
    assert any("без /payments/yookassa" in record.message for record in caplog.records)

    api = AsyncMock()
    api.get_username.return_value = ""

    html = _run(bot.handle_pay_result(_Request("success", api))).text

    assert "Вернитесь в приложение MAX вручную" in html
