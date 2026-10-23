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
import uuid
from decimal import Decimal
from typing import Optional

import aiohttp

from config import (
    PAYMENT_PROVIDER,
    WEBHOOK_URL,
    YOOKASSA_PAYMENT_PASSWORD,
    YOOKASSA_SECRET_KEY,
    YOOKASSA_SHOP_ID,
    YOOMONEY_NOTIFICATION_SECRET,
)
from utils.tls import build_ssl_context

logger = logging.getLogger("bot.payments")

YOOKASSA_API_BASE = "https://api.yookassa.ru/v3"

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


def yookassa_configured() -> bool:
    """Есть ли shopId и секретный ключ для работы с API ЮKassa."""
    return bool(YOOKASSA_SHOP_ID and YOOKASSA_SECRET_KEY)


def yookassa_enabled() -> bool:
    """Можно ли создавать платежи: ключи есть и провайдер не переключён на ЮMoney.

    Пустой `PAYMENT_PROVIDER` при заданных ключах считаем ЮKassa: иначе человек,
    вставивший реквизиты, но забывший переменную провайдера, получил бы бота,
    который молча не создаёт платежи. О забытой переменной предупреждает старт.
    """
    return yookassa_configured() and PAYMENT_PROVIDER in ("", "yookassa")


def yookassa_notification_url() -> str:
    """Адрес, который нужно прописать в кабинете ЮKassa (Интеграция → HTTP-уведомления).

    Это НЕ корень домена: `/` отвечает «bot is alive» и на уведомление не реагирует.
    """
    base = (WEBHOOK_URL or "").rstrip("/")
    return f"{base}/payments/yookassa"


def describe_yookassa_account(me: dict) -> str:
    """Строка про аккаунт по ответу `GET /v3/me` — без секретов."""
    if not isinstance(me, dict):
        return "ответ не распознан"
    shop_id = me.get("account_id") or me.get("shop_id") or "?"
    mode = "ТЕСТОВЫЙ" if me.get("test") else "боевой"
    status = me.get("status") or me.get("account_status") or "?"
    return f"магазин {shop_id}, режим: {mode}, статус: {status}"


def provider_configured() -> bool:
    """Есть ли всё нужное для автоматической проверки уведомлений."""
    if PAYMENT_PROVIDER == "yoomoney":
        return bool(YOOMONEY_NOTIFICATION_SECRET)
    if PAYMENT_PROVIDER == "yookassa":
        return yookassa_configured() or bool(YOOKASSA_SHOP_ID and YOOKASSA_PAYMENT_PASSWORD)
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


# ==================== ЮKassa: актуальный API (v3) ====================
# Уведомления нового API не подписаны: подлинность подтверждают проверкой
# источника и повторным запросом платежа (так рекомендует документация ЮKassa).

def _yookassa_auth() -> Optional[aiohttp.BasicAuth]:
    if not yookassa_configured():
        return None
    return aiohttp.BasicAuth(YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY)


def is_modern_yookassa_notification(data: dict) -> bool:
    """Уведомление нового API: {'type': 'notification', 'event': ..., 'object': {...}}."""
    return isinstance(data.get("object"), dict) and "event" in data


def parse_yookassa_notification(data: dict) -> dict:
    """Достаёт из уведомления нового API то, что нужно боту."""
    obj = data.get("object") or {}
    metadata = obj.get("metadata") or {}
    return {
        "event": data.get("event"),
        "status": obj.get("status"),
        "external_id": obj.get("id"),
        "payment_id": metadata.get("payment_id"),
        "amount": (obj.get("amount") or {}).get("value"),
    }


async def create_yookassa_payment(
    payment: dict, return_url: str, description: str
) -> Optional[dict]:
    """Создаёт платёж в API ЮKassa и возвращает ответ API (со ссылкой на оплату).

    None — если реквизиты не заданы или ЮKassa отклонила запрос: тогда работает
    ручное подтверждение оплаты администратором.
    """
    auth = _yookassa_auth()
    if auth is None:
        logger.info("ЮKassa: реквизиты не заданы, платёж не создаём")
        return None

    amount = Decimal(str(payment.get("amount") or 0)).quantize(Decimal("0.01"))
    body = {
        "amount": {"value": f"{amount:.2f}", "currency": "RUB"},
        "capture": True,
        "confirmation": {"type": "redirect", "return_url": return_url},
        "description": description[:128],
        "metadata": {
            "payment_id": str(payment.get("payment_id")),
            "listing_id": str(payment.get("listing_id")),
        },
    }
    headers = {"Idempotence-Key": str(uuid.uuid4())}
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15),
            connector=aiohttp.TCPConnector(ssl=build_ssl_context()),
        ) as session:
            async with session.post(
                f"{YOOKASSA_API_BASE}/payments", json=body, auth=auth, headers=headers
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status >= 400:
                    logger.error("ЮKassa отклонила платёж (%s): %s", resp.status, data)
                    return None
                return data if isinstance(data, dict) else None
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.warning("ЮKassa недоступна при создании платежа: %s", exc)
        return None


async def fetch_yookassa_payment(external_id: str) -> Optional[dict]:
    """Запрашивает платёж в API ЮKassa — способ проверки уведомления."""
    auth = _yookassa_auth()
    if auth is None or not external_id:
        return None
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15),
            connector=aiohttp.TCPConnector(ssl=build_ssl_context()),
        ) as session:
            async with session.get(
                f"{YOOKASSA_API_BASE}/payments/{external_id}", auth=auth
            ) as resp:
                if resp.status >= 400:
                    logger.warning("ЮKassa не отдала платёж %s: HTTP %s", external_id, resp.status)
                    return None
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else None
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.warning("ЮKassa недоступна при проверке платежа %s: %s", external_id, exc)
        return None


async def fetch_yookassa_account() -> Optional[dict]:
    """`GET /v3/me`: проверка реквизитов без создания платежа.

    Полезно на старте и в диагностике: сразу видно, приняла ли ЮKassa ключи,
    тестовый это магазин или боевой. Секретный ключ никуда не выводится.
    """
    auth = _yookassa_auth()
    if auth is None:
        return None
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15),
            connector=aiohttp.TCPConnector(ssl=build_ssl_context()),
        ) as session:
            async with session.get(f"{YOOKASSA_API_BASE}/me", auth=auth) as resp:
                if resp.status == 401:
                    logger.error("ЮKassa не приняла ключи (401): проверьте shopId и ключ")
                    return None
                if resp.status >= 400:
                    logger.warning("ЮKassa /me ответила HTTP %s", resp.status)
                    return None
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else None
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.warning("ЮKassa недоступна при проверке аккаунта: %s", exc)
        return None
