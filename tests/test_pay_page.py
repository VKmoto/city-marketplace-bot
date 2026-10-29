"""Страница возврата после оплаты: успех ведёт в «Мои объявления» мини-приложения."""
import asyncio
from unittest.mock import AsyncMock

import bot


def _run(coro):
    return asyncio.run(coro)


class _Request:
    def __init__(self, result: str, api, query=None):
        self.match_info = {"result": result}
        self.app = {"max_api": api}
        self.query = query or {}


class _EmailRequest:
    """POST /pay/email: форма приходит из браузера."""

    def __init__(self, form: dict, api):
        self.app = {"max_api": api}
        self.match_info = {}
        self._form = form

    async def post(self):
        return self._form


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


def test_post_to_root_warns_about_misconfiguration(caplog):
    """Уведомление на корень домена не должно проходить молча."""
    import logging
    from types import SimpleNamespace

    with caplog.at_level(logging.WARNING, logger="bot"):
        response = _run(bot.handle_root_post(SimpleNamespace(path="/")))

    assert response.status == 404
    assert any("без /payments/yookassa" in record.message for record in caplog.records)


# ==================== Почта для чека на странице успеха ====================

def _signed_query(payment_id: int = 42) -> dict:
    from utils import payments

    return {"p": str(payment_id), "t": payments.pay_return_token(payment_id)}


def test_success_page_offers_email_for_the_receipt():
    """Чек НПД формируется вручную — адрес спрашиваем на странице успеха."""
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    html = _run(bot.handle_pay_result(
        _Request("success", api, query=_signed_query())
    )).text

    assert "action='/pay/email'" in html
    assert "type='email'" in html, "в браузере работает встроенная проверка формата"
    assert "Чек на почту" in html
    assert "Это необязательно" in html


def test_success_page_without_token_has_no_email_form():
    """Без подписи страница не знает платёж — форму не показываем."""
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    html = _run(bot.handle_pay_result(_Request("success", api))).text

    assert "/pay/email" not in html


def test_forged_token_does_not_open_the_payment():
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"

    html = _run(bot.handle_pay_result(
        _Request("success", api, query={"p": "42", "t": "deadbeef"})
    )).text

    assert "/pay/email" not in html


def test_email_is_saved_for_the_payment(monkeypatch):
    import models

    saved = []
    monkeypatch.setattr(models, "set_payment_email",
                        lambda pid, email: saved.append((pid, email)) or True)
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    form = dict(_signed_query(), email="Ivan.Petrov@Mail.RU")

    response = _run(bot.handle_pay_email(_EmailRequest(form, api)))

    assert response.status == 200
    assert saved == [(42, "ivan.petrov@mail.ru")], "адрес нормализован"
    assert "Почта сохранена" in response.text
    assert "ivan.petrov@mail.ru" in response.text


def test_bad_email_is_rejected_with_a_hint(monkeypatch):
    import models

    saved = []
    monkeypatch.setattr(models, "set_payment_email",
                        lambda pid, email: saved.append((pid, email)) or True)
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    form = dict(_signed_query(), email="bad@@mail")

    response = _run(bot.handle_pay_email(_EmailRequest(form, api)))

    assert response.status == 400
    assert saved == [], "с опечаткой не сохраняем"
    assert "опечатка" in response.text
    assert "bad@@mail" in response.text, "введённое остаётся в поле"


def test_email_is_not_saved_with_a_forged_token(monkeypatch):
    import models

    saved = []
    monkeypatch.setattr(models, "set_payment_email",
                        lambda pid, email: saved.append((pid, email)) or True)
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    form = {"p": "42", "t": "deadbeef", "email": "ivan@mail.ru"}

    response = _run(bot.handle_pay_email(_EmailRequest(form, api)))

    assert response.status == 400
    assert saved == [], "чужой платёж не трогаем"


def test_email_for_missing_payment_is_not_found(monkeypatch):
    import models

    monkeypatch.setattr(models, "set_payment_email", lambda pid, email: False)
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    form = dict(_signed_query(), email="ivan@mail.ru")

    response = _run(bot.handle_pay_email(_EmailRequest(form, api)))

    assert response.status == 404


def test_pay_return_url_carries_the_payment_and_a_signature():
    from utils import payments

    url = payments.pay_return_url(42)

    assert "p=42" in url and "t=" in url
    assert payments.check_pay_return_token(42, payments.pay_return_token(42))
    assert not payments.check_pay_return_token(43, payments.pay_return_token(42))


def test_email_validator_accepts_normal_addresses():
    from utils.validation import valid_email

    assert valid_email("name@mail.ru") == ("name@mail.ru", None)
    assert valid_email(" Name.Surname@ya.ru ") == ("name.surname@ya.ru", None)
    assert valid_email("") == ("", None), "поле необязательное"


def test_email_validator_rejects_typos():
    from utils.validation import valid_email

    for bad in ("name", "name@", "@mail.ru", "name@mail", "a b@mail.ru", "x@@y.ru"):
        email, error = valid_email(bad)
        assert email is None and error, f"{bad} должен быть отклонён"

    api = AsyncMock()
    api.get_username.return_value = ""

    html = _run(bot.handle_pay_result(_Request("success", api))).text

    assert "Вернитесь в приложение MAX вручную" in html
