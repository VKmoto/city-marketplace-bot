"""Платёжный контур продвижения объявлений.

Сейчас провайдер не подключён, поэтому работает ручной режим: продавец создаёт
заявку на продвижение, а оплату подтверждает админ в админ-панели.

Когда появится `PAYMENT_PROVIDER`, тот же контур заработает автоматически:
провайдер присылает HTTP-уведомление на `/payments/<provider>`, подпись проверяет
`check_notification()`, оплата подтверждается идемпотентно, продвижение включается.
Тогда же добавится создание платежа через API провайдера (ссылка на оплату).

Порядок полей для подписи и способ подтверждения сверяйте с документацией
провайдера при подключении: ЮMoney меняет состав параметров уведомлений.
"""
import hashlib
import hmac
import logging
from typing import Optional

from config import (
    PAYMENT_PROVIDER,
    YOOKASSA_PAYMENT_PASSWORD,
    YOOKASSA_SHOP_ID,
    YOOMONEY_NOTIFICATION_SECRET,
)

logger = logging.getLogger("bot.payments")

# Порядок параметров для sha1 в уведомлениях ЮMoney (перевод на кошелёк).
YOOMONEY_SHA1_FIELDS = (
    "notification_type",
    "operation_id",
    "amount",
    "currency",
    "datetime",
    "sender",
    "codepro",
    "notification_secret",
    "label",
)

# Порядок параметров для md5 в старом протоколе ЮKassa.
YOOKASSA_MD5_FIELDS = (
    "action",
    "orderSumAmount",
    "orderSumCurrencyPaycash",
    "orderSumBankPaycash",
    "shopId",
    "invoiceId",
    "customerNumber",
    "shopPassword",
)


def provider_configured() -> bool:
    """Есть ли всё нужное для автоматической проверки уведомлений."""
    if PAYMENT_PROVIDER == "yoomoney":
        return bool(YOOMONEY_NOTIFICATION_SECRET)
    if PAYMENT_PROVIDER == "yookassa":
        return bool(YOOKASSA_SHOP_ID and YOOKASSA_PAYMENT_PASSWORD)
    return False


def check_notification(provider: str, data: dict) -> bool:
    """Проверяет подлинность HTTP-уведомления провайдера."""
    provider = (provider or "").lower()
    if provider == "yoomoney":
        return _check_yoomoney(data)
    if provider == "yookassa":
        return _check_yookassa(data)
    logger.warning("Неизвестный платёжный провайдер: %s", provider)
    return False


def _check_yoomoney(data: dict) -> bool:
    received = str(data.get("sha1") or "").lower()
    if not YOOMONEY_NOTIFICATION_SECRET or not received:
        return False
    parts = [
        YOOMONEY_NOTIFICATION_SECRET if field == "notification_secret"
        else str(data.get(field, ""))
        for field in YOOMONEY_SHA1_FIELDS
    ]
    expected = hashlib.sha1("&".join(parts).encode("utf-8")).hexdigest().lower()
    return hmac.compare_digest(expected, received)


def _check_yookassa(data: dict) -> bool:
    received = str(data.get("md5") or "").upper()
    if not YOOKASSA_PAYMENT_PASSWORD or not received:
        return False
    parts = [
        YOOKASSA_PAYMENT_PASSWORD if field == "shopPassword"
        else str(data.get(field, ""))
        for field in YOOKASSA_MD5_FIELDS
    ]
    expected = hashlib.md5(";".join(parts).encode("utf-8")).hexdigest().upper()
    return hmac.compare_digest(expected, received)


def extract_external_id(provider: str, data: dict) -> Optional[str]:
    """Находит наш идентификатор платежа в уведомлении провайдера."""
    provider = (provider or "").lower()
    if provider == "yoomoney":
        return data.get("label") or None
    if provider == "yookassa":
        return data.get("invoiceId") or data.get("orderNumber") or None
    return data.get("external_id") or data.get("label") or None


def should_activate(provider: str, data: dict) -> bool:
    """Оплата действительно прошла (а не предварительная проверка заказа)."""
    provider = (provider or "").lower()
    if provider == "yoomoney":
        # уведомление о входящем переводе = деньги пришли
        return "incoming" in str(data.get("notification_type", "")).lower()
    if provider == "yookassa":
        # в старом протоколе деньги подтверждает именно paymentAviso
        return str(data.get("action", "")) == "paymentAviso"
    return False


def extract_amount(provider: str, data: dict) -> Optional[float]:
    """Сумма из уведомления — для сверки с суммой заявки."""
    provider = (provider or "").lower()
    if provider == "yoomoney":
        raw = data.get("withdraw_amount") or data.get("amount")
    elif provider == "yookassa":
        raw = data.get("orderSumAmount")
    else:
        raw = data.get("amount")
    try:
        return float(str(raw).replace(",", ".")) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None
