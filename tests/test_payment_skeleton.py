"""Каркас оплаты: цены из переменной, место оплаты в боте, API ЮKassa и её уведомления."""
import asyncio
from unittest.mock import AsyncMock

import handlers.seller as seller
import models
from config import PROMOTION_BASE_PRICE, PROMOTION_PRICES
from utils import fsm, payments

LISTING_ID = 5
SELLER_ID = 900


def _run(coro):
    return asyncio.run(coro)


def _listing(**kwargs) -> dict:
    base = {"listing_id": LISTING_ID, "seller_id": SELLER_ID, "title": "Велосипед",
            "status": "active", "price": 5000}
    base.update(kwargs)
    return base


def _payment(**kwargs) -> dict:
    row = {"payment_id": 42, "listing_id": LISTING_ID, "user_id": SELLER_ID,
           "amount": PROMOTION_PRICES[7], "days": 7, "status": "pending",
           "external_id": "p-abc", "provider": "manual"}
    row.update(kwargs)
    return row


# ==================== Подключение ЮKassa ====================

def test_notification_url_points_to_provider_path(monkeypatch):
    """Корень домена отвечает «bot is alive» — ЮKassa нужен /payments/yookassa."""
    monkeypatch.setattr(payments, "WEBHOOK_URL", "https://example.amvera.tech/")
    assert payments.yookassa_notification_url() == (
        "https://example.amvera.tech/payments/yookassa"
    )


def test_account_description_marks_test_shop():
    text = payments.describe_yookassa_account(
        {"account_id": "123456", "test": True, "status": "enabled"}
    )
    assert "123456" in text and "ТЕСТОВЫЙ" in text
    assert "ТЕСТОВЫЙ" not in payments.describe_yookassa_account(
        {"account_id": "9", "test": False, "status": "enabled"}
    )


def test_enabled_requires_keys(monkeypatch):
    monkeypatch.setattr(payments, "YOOKASSA_SHOP_ID", "")
    monkeypatch.setattr(payments, "YOOKASSA_SECRET_KEY", "")
    monkeypatch.setattr(payments, "PAYMENT_PROVIDER", "yookassa")
    assert payments.yookassa_enabled() is False

    monkeypatch.setattr(payments, "YOOKASSA_SHOP_ID", "123")
    monkeypatch.setattr(payments, "YOOKASSA_SECRET_KEY", "test_key")
    assert payments.yookassa_enabled() is True, "пустой провайдер при ключах = ЮKassa"

    monkeypatch.setattr(payments, "PAYMENT_PROVIDER", "yoomoney")
    assert payments.yookassa_enabled() is False, "явно выбран другой провайдер"


def test_account_check_is_skipped_without_keys(monkeypatch):
    monkeypatch.setattr(payments, "YOOKASSA_SHOP_ID", "")
    monkeypatch.setattr(payments, "YOOKASSA_SECRET_KEY", "")
    assert _run(payments.fetch_yookassa_account()) is None


def test_auth_error_explains_wrong_gateway(monkeypatch):
    """401 «Authentication type is not allowed» — ключ от другого API, а не «неверный пароль»."""
    monkeypatch.setattr(payments, "YOOKASSA_SHOP_ID", "123456")
    monkeypatch.setattr(payments, "YOOKASSA_SECRET_KEY", "test_abcdefghijklmnop")
    text = payments.explain_auth_error(401, {
        "type": "error", "code": "invalid_credentials",
        "description": "Authentication type is not allowed", "parameter": "Authorization",
    })
    assert "401" in text
    assert "шлюз" in text.lower()
    assert "123456" in text or "shopId" in text
    assert "test_abcdefghijklmnop" not in text, "секрет в лог попадать не должен"


def test_credentials_diagnosis_flags_formatting(monkeypatch):
    monkeypatch.setattr(payments, "YOOKASSA_SHOP_ID", '"123456"')
    monkeypatch.setattr(payments, "YOOKASSA_SECRET_KEY", " test_key \n")
    notes = "\n".join(payments.credentials_diagnosis())
    assert "кавычки" in notes
    assert "пробелы" in notes or "перевод" in notes


def test_no_explanation_for_other_errors():
    assert payments.explain_auth_error(500, {"description": "oops"}) == ""


# ==================== Цены из переменной окружения ====================

def test_prices_follow_the_agreed_formula():
    assert PROMOTION_PRICES[3] == PROMOTION_BASE_PRICE
    assert PROMOTION_PRICES[7] == PROMOTION_BASE_PRICE * 2
    assert PROMOTION_PRICES[30] == PROMOTION_BASE_PRICE * 8


def test_base_price_comes_from_env():
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    env = {
        k: v for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "REDIS_URL", "MAX_BOT_TOKEN", "WEBHOOK_SECRET",
                     "WEBHOOK_URL", "ADMIN_USER_ID", "PROMOTION_BASE_PRICE")
    }
    env.update({
        "MAX_BOT_TOKEN": "t",
        "DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
        "REDIS_URL": "redis://localhost:6379/0",
        "WEBHOOK_SECRET": "test-secret-123",
        "WEBHOOK_URL": "https://example.com",
        "PROMOTION_BASE_PRICE": "150",
        "PYTHONIOENCODING": "utf-8",
    })
    code = "import config; print(config.PROMOTION_PRICES[3], config.PROMOTION_PRICES[7], config.PROMOTION_PRICES[30])"
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "150 300 1200"


def test_zero_base_price_is_rejected():
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    env = {
        k: v for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "REDIS_URL", "MAX_BOT_TOKEN", "WEBHOOK_SECRET",
                     "WEBHOOK_URL", "ADMIN_USER_ID", "PROMOTION_BASE_PRICE")
    }
    env.update({
        "MAX_BOT_TOKEN": "t",
        "DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
        "REDIS_URL": "redis://localhost:6379/0",
        "WEBHOOK_SECRET": "test-secret-123",
        "WEBHOOK_URL": "https://example.com",
        "PROMOTION_BASE_PRICE": "0",
        "PYTHONIOENCODING": "utf-8",
    })
    result = subprocess.run(
        [sys.executable, "-c", "import config"], cwd=root, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode != 0
    assert "PROMOTION_BASE_PRICE" in (result.stderr or "")


# ==================== Место оплаты в боте ====================

def _setup(monkeypatch, *, payment=None, provider="", configured=False, created=None):
    monkeypatch.setattr(seller, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(seller, "get_payment", lambda pid: payment if payment is not None else _payment())
    # Провайдер включён, когда выбрана ЮKassa и есть ключи (см. payments.yookassa_enabled)
    monkeypatch.setattr(
        seller.payments, "yookassa_enabled",
        lambda: provider == "yookassa" and configured,
    )
    monkeypatch.setattr(seller.payments, "yookassa_configured", lambda: configured)
    called = []

    async def fake_create(payment_row, return_url, description):
        called.append((payment_row.get("payment_id"), return_url, description))
        return created

    monkeypatch.setattr(seller.payments, "create_yookassa_payment", fake_create)
    ext = []
    monkeypatch.setattr(seller, "set_payment_external_id", lambda pid, e: ext.append((pid, e)))
    return called, ext


def test_payment_screen_has_pay_button(monkeypatch, fake_redis):
    _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-1")

    _run(seller._render_payment_screen(
        SELLER_ID, api, "m-1", _payment(), _listing()
    ))

    text = api.update_message.await_args.args[1]
    assert "Оплата продвижения" in text and "Срок: 7 дн." in text
    payloads = {b["payload"] for r in api.update_message.await_args.kwargs["attachments"][0]
                ["payload"]["buttons"] for b in r}
    assert "pay:42" in payloads
    assert f"myedit:{LISTING_ID}" in payloads


def test_pay_without_credentials_falls_back_to_manual(monkeypatch, fake_redis):
    """Провайдер не настроен — плашка, а не экран."""
    called, ext = _setup(monkeypatch, provider="", configured=False)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-1"}}}
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-2")

    _run(seller.on_callback({"payload": "pay:42", "user": {"user_id": SELLER_ID}}, api))

    assert called == []
    assert "Онлайн-оплата ещё подключается" in api.send_message.await_args.kwargs["text"]


def test_pay_creates_yookassa_payment_and_shows_link(monkeypatch, fake_redis):
    called, ext = _setup(
        monkeypatch, provider="yookassa", configured=True,
        created={"id": "yk-1", "confirmation": {"confirmation_url": "https://yookassa.ru/pay/1"}},
    )
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-3")

    _run(seller.on_callback({"payload": "pay:42", "user": {"user_id": SELLER_ID}}, api))

    assert called and called[0][0] == 42
    assert ext == [(42, "yk-1")]
    text = api.update_message.await_args.args[1]
    assert "https://yookassa.ru/pay/1" in text


def test_pay_falls_back_when_provider_fails(monkeypatch, fake_redis):
    _setup(monkeypatch, provider="yookassa", configured=True, created=None)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-2"}}}
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-4")

    _run(seller.on_callback({"payload": "pay:42", "user": {"user_id": SELLER_ID}}, api))

    assert "Онлайн-оплата ещё подключается" in api.send_message.await_args.kwargs["text"]


def test_pay_of_foreign_request_is_rejected(monkeypatch, fake_redis):
    _setup(monkeypatch, payment=_payment(user_id=12345))
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-3"}}}
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-5")

    _run(seller.on_callback({"payload": "pay:42", "user": {"user_id": SELLER_ID}}, api))

    assert "не найдена" in api.send_message.await_args.kwargs["text"]


def test_pay_of_processed_request_is_rejected(monkeypatch, fake_redis):
    _setup(monkeypatch, payment=_payment(status="succeeded"))
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-4"}}}
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-6")

    _run(seller.on_callback({"payload": "pay:42", "user": {"user_id": SELLER_ID}}, api))

    assert "уже обработана" in api.send_message.await_args.kwargs["text"]


# ==================== API ЮKassa (без живых запросов) ====================

def test_create_payment_returns_none_without_credentials(monkeypatch):
    monkeypatch.setattr(payments, "YOOKASSA_SHOP_ID", "")
    monkeypatch.setattr(payments, "YOOKASSA_SECRET_KEY", "")
    assert _run(payments.create_yookassa_payment(_payment(), "https://x/pay/success", "d")) is None


def test_modern_notification_shape():
    data = {"type": "notification", "event": "payment.succeeded",
            "object": {"id": "yk-1", "status": "succeeded",
                       "amount": {"value": "198.00", "currency": "RUB"},
                       "metadata": {"payment_id": "42"}}}
    assert payments.is_modern_yookassa_notification(data) is True
    parsed = payments.parse_yookassa_notification(data)
    assert parsed["event"] == "payment.succeeded"
    assert parsed["payment_id"] == "42"
    assert parsed["external_id"] == "yk-1"
    assert parsed["amount"] == "198.00"


def test_legacy_form_is_not_modern():
    assert payments.is_modern_yookassa_notification({"action": "paymentAviso"}) is False


# ==================== Уведомления нового API ====================

def _yookassa_notification(event="payment.succeeded") -> dict:
    return {
        "type": "notification", "event": event,
        "object": {"id": "yk-1", "status": "succeeded",
                   "amount": {"value": "198.00", "currency": "RUB"},
                   "metadata": {"payment_id": "42"}},
    }


def _patch_bot_models(monkeypatch, payment):
    monkeypatch.setattr(models, "get_payment", lambda pid: payment)
    monkeypatch.setattr(models, "get_payment_by_external_id", lambda ext: payment)
    monkeypatch.setattr(models, "mark_payment_succeeded", lambda pid: True)
    activated = []
    monkeypatch.setattr(models, "activate_promotion", lambda lid, days: activated.append((lid, days)))
    return activated


def test_modern_notification_activates_after_api_check(monkeypatch):
    import bot

    activated = _patch_bot_models(monkeypatch, _payment())

    async def confirmed(external_id):
        return {"id": external_id, "status": "succeeded", "amount": {"value": "198.00"}}

    monkeypatch.setattr(payments, "fetch_yookassa_payment", confirmed)
    api = AsyncMock()

    _run(bot.process_payment_notification(api, "yookassa", _yookassa_notification()))

    assert activated == [(LISTING_ID, 7)]


def test_modern_notification_without_api_confirmation_is_ignored(monkeypatch):
    """Телу уведомления не доверяем: нет подтверждения из API — продвижение не включаем."""
    import bot

    activated = _patch_bot_models(monkeypatch, _payment())

    async def not_confirmed(external_id):
        return {"id": external_id, "status": "pending"}

    monkeypatch.setattr(payments, "fetch_yookassa_payment", not_confirmed)
    api = AsyncMock()

    _run(bot.process_payment_notification(api, "yookassa", _yookassa_notification()))

    assert activated == []


def test_modern_notification_with_other_event_is_ignored(monkeypatch):
    """Прочие события (например, ожидание подтверждения) ничего не включают.

    `payment.canceled` — не «прочее»: он закрывает заявку, см. tests/test_payments.py.
    """
    import bot

    activated = _patch_bot_models(monkeypatch, _payment())

    async def confirmed(external_id):
        return {"id": external_id, "status": "succeeded", "amount": {"value": "198.00"}}

    monkeypatch.setattr(payments, "fetch_yookassa_payment", confirmed)
    api = AsyncMock()

    _run(bot.process_payment_notification(
        api, "yookassa", _yookassa_notification("payment.waiting_for_capture")
    ))

    assert activated == []


def test_modern_notification_amount_mismatch_ignored(monkeypatch):
    import bot

    activated = _patch_bot_models(monkeypatch, _payment(amount=1))

    async def confirmed(external_id):
        return {"id": external_id, "status": "succeeded", "amount": {"value": "198.00"}}

    monkeypatch.setattr(payments, "fetch_yookassa_payment", confirmed)
    api = AsyncMock()

    _run(bot.process_payment_notification(api, "yookassa", _yookassa_notification()))

    assert activated == []
