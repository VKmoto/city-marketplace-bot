"""Тесты продвижения и оплаты: подписи провайдеров, заявка, подтверждение, уведомления."""
import asyncio
import hashlib
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.seller as seller
import models
from config import ADMIN_USER_ID, PROMOTION_PRICES
from keyboards import kb_payment_card, kb_promo_durations
from utils import audit, fsm, payments

LISTING_ID = 5
SELLER_ID = 900


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb) -> set:
    return {btn["payload"] for row in kb["payload"]["buttons"] for btn in row}


def _listing(**kwargs) -> dict:
    base = {"listing_id": LISTING_ID, "seller_id": SELLER_ID, "title": "Велосипед",
            "status": "active", "price": 5000}
    base.update(kwargs)
    return base


# ==================== Подписи провайдеров ====================

def _sign_yoomoney(data: dict, secret: str) -> str:
    parts = [
        secret if field == "notification_secret" else str(data.get(field, ""))
        for field in payments.YOOMONEY_SHA1_FIELDS
    ]
    return hashlib.sha1("&".join(parts).encode("utf-8")).hexdigest()


def _yoomoney_notification(secret: str = "secret123") -> dict:
    data = {
        "notification_type": "p2p-incoming", "operation_id": "op-1", "amount": "99.00",
        "currency": "643", "datetime": "2026-10-01T12:00:00Z", "sender": "4100111",
        "codepro": "false", "label": "p-abc123",
    }
    data["sha1"] = _sign_yoomoney(data, secret)
    return data


def test_yoomoney_signature_accepted(monkeypatch):
    monkeypatch.setattr(payments, "YOOMONEY_NOTIFICATION_SECRET", "secret123")
    assert payments.check_notification("yoomoney", _yoomoney_notification()) is True


def test_yoomoney_signature_rejected_on_tamper(monkeypatch):
    monkeypatch.setattr(payments, "YOOMONEY_NOTIFICATION_SECRET", "secret123")
    data = _yoomoney_notification()
    data["amount"] = "9999.00"           # подпись больше не сходится
    assert payments.check_notification("yoomoney", data) is False


def test_yoomoney_without_secret_rejected(monkeypatch):
    monkeypatch.setattr(payments, "YOOMONEY_NOTIFICATION_SECRET", "")
    assert payments.check_notification("yoomoney", _yoomoney_notification()) is False


def _yookassa_notification(password: str = "pass123") -> dict:
    data = {
        "action": "paymentAviso", "orderSumAmount": "199.00", "orderSumCurrencyPaycash": "643",
        "orderSumBankPaycash": "1001", "shopId": "12345", "invoiceId": "p-abc123",
        "customerNumber": "900",
    }
    parts = [
        password if field == "shopPassword" else str(data.get(field, ""))
        for field in payments.YOOKASSA_MD5_FIELDS
    ]
    data["md5"] = hashlib.md5(";".join(parts).encode("utf-8")).hexdigest().upper()
    return data


def test_yookassa_signature_accepted(monkeypatch):
    monkeypatch.setattr(payments, "YOOKASSA_PAYMENT_PASSWORD", "pass123")
    assert payments.check_notification("yookassa", _yookassa_notification()) is True


def test_unknown_provider_rejected():
    assert payments.check_notification("sberbank", {"sha1": "x"}) is False


def test_should_activate_only_on_real_payment(monkeypatch):
    assert payments.should_activate("yoomoney", {"notification_type": "p2p-incoming"}) is True
    assert payments.should_activate("yoomoney", {"notification_type": "check"}) is False
    assert payments.should_activate("yookassa", {"action": "paymentAviso"}) is True
    assert payments.should_activate("yookassa", {"action": "checkOrder"}) is False


def test_external_id_and_amount_extraction():
    assert payments.extract_external_id("yoomoney", {"label": "p-1"}) == "p-1"
    assert payments.extract_external_id("yookassa", {"invoiceId": "p-2"}) == "p-2"
    assert payments.extract_amount("yoomoney", {"withdraw_amount": "98.50"}) == 98.5
    assert payments.extract_amount("yookassa", {"orderSumAmount": "199.00"}) == 199.0
    assert payments.extract_amount("yoomoney", {}) is None


# ==================== Продавец: заявка на продвижение ====================

def _seller_setup(monkeypatch, *, pending=None, enabled=True):
    monkeypatch.setattr(seller, "PROMOTION_ENABLED", enabled)
    monkeypatch.setattr(seller, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(seller, "get_pending_payment_for_listing", lambda lid: pending)
    created = []
    monkeypatch.setattr(
        seller, "create_payment",
        lambda listing_id, user_id, amount, days: created.append((listing_id, user_id, amount, days)) or 42,
    )
    logged = []
    monkeypatch.setattr(seller, "log_action", lambda *a, **k: logged.append(a))
    return created, logged


def test_promo_keyboard_lists_prices():
    kb = kb_promo_durations(LISTING_ID, PROMOTION_PRICES)
    payloads = _payloads(kb)
    for days in PROMOTION_PRICES:
        assert f"promo:{LISTING_ID}:{days}" in payloads
    labels = [b["text"] for r in kb["payload"]["buttons"] for b in r]
    assert any("₽" in t for t in labels)


def test_promo_menu_shows_durations(monkeypatch, fake_redis):
    _seller_setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-1")

    _run(seller.on_callback({"payload": f"promo_menu:{LISTING_ID}",
                             "user": {"user_id": SELLER_ID}}, api))

    assert "На сколько дней" in api.update_message.await_args.args[1]


def test_promo_menu_when_disabled(monkeypatch, fake_redis):
    """Продвижение выключено — это плашка, а не отдельный экран."""
    _seller_setup(monkeypatch, enabled=False)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-1"}}}
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-2")

    _run(seller.on_callback({"payload": f"promo_menu:{LISTING_ID}",
                             "user": {"user_id": SELLER_ID}}, api))

    assert "не подключено" in api.send_message.await_args.kwargs["text"]


def test_existing_request_is_not_duplicated(monkeypatch, fake_redis):
    """Заявка уже есть — тоже плашка, второй экран не плодим."""
    created, _ = _seller_setup(monkeypatch, pending={"days": 7, "amount": 199})
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "toast-2"}}}
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-3")

    _run(seller.on_callback({"payload": f"promo:{LISTING_ID}:3",
                             "user": {"user_id": SELLER_ID}}, api))

    assert created == []
    assert "уже создана" in api.send_message.await_args.kwargs["text"]


def test_promotion_request_creates_payment_and_notifies_admin(monkeypatch, fake_redis):
    created, logged = _seller_setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-4")

    _run(seller.on_callback({"payload": f"promo:{LISTING_ID}:7",
                             "user": {"user_id": SELLER_ID}}, api))

    assert created == [(LISTING_ID, SELLER_ID, PROMOTION_PRICES[7], 7)]
    assert logged and logged[0][1] == audit.ACTION_PROMO_REQUEST
    recipients = [c.kwargs.get("user_id") for c in api.send_message.await_args_list]
    assert ADMIN_USER_ID in recipients
    text = api.update_message.await_args.args[1]
    assert "Оплата продвижения" in text and "К оплате" in text
    payloads = {b["payload"] for r in api.update_message.await_args.kwargs["attachments"][0]
                ["payload"]["buttons"] for b in r}
    assert "pay:42" in payloads


def test_promotion_price_must_exist(monkeypatch, fake_redis):
    created, _ = _seller_setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-5")

    _run(seller.on_callback({"payload": f"promo:{LISTING_ID}:999",
                             "user": {"user_id": SELLER_ID}}, api))

    assert created == []


# ==================== Админ: подтверждение оплаты ====================

def _admin_setup(monkeypatch):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    logged = []
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(admin, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(admin, "list_pending_payments", lambda limit=10: [])
    # Продвижение включает utils.billing — он читает модель напрямую
    monkeypatch.setattr(models, "get_listing", lambda lid: _listing())
    return logged


def _payment(**kwargs) -> dict:
    row = {"payment_id": 42, "listing_id": LISTING_ID, "user_id": SELLER_ID,
           "amount": 199, "days": 7, "status": "pending", "external_id": "p-abc",
           "provider": "manual"}
    row.update(kwargs)
    return row


def test_admin_sees_payment_card(monkeypatch, fake_redis):
    _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "get_payment", lambda pid: _payment())
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-1")

    _run(admin.on_callback({"payload": "admin_pay:42", "user": {"user_id": ADMIN_USER_ID}}, api))

    text = api.update_message.await_args.args[1]
    assert "199" in text and "7 дн" in text and "p-abc" in text


def test_admin_confirms_payment_and_activates_promotion(monkeypatch, fake_redis):
    logged = _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "get_payment", lambda pid: _payment())
    monkeypatch.setattr(admin, "mark_payment_succeeded", lambda pid: True)
    activated = []
    monkeypatch.setattr(models, "activate_promotion",
                        lambda lid, days: activated.append((lid, days)))
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-2")

    _run(admin.on_callback({"payload": "admin_pay_ok:42", "user": {"user_id": ADMIN_USER_ID}}, api))

    assert activated == [(LISTING_ID, 7)]
    assert audit.ACTION_PROMO_ACTIVATED in [a[1] for a in logged]
    assert SELLER_ID in [c.kwargs.get("user_id") for c in api.send_message.await_args_list]


def test_confirm_is_idempotent(monkeypatch, fake_redis):
    _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "get_payment", lambda pid: _payment(status="succeeded"))
    monkeypatch.setattr(admin, "mark_payment_succeeded", lambda pid: False)
    activated = []
    monkeypatch.setattr(models, "activate_promotion", lambda lid, days: activated.append(lid))
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-3")

    _run(admin.on_callback({"payload": "admin_pay_ok:42", "user": {"user_id": ADMIN_USER_ID}}, api))

    assert activated == []
    assert "уже обработана" in api.send_message.await_args.kwargs["text"]


def test_admin_rejects_payment(monkeypatch, fake_redis):
    logged = _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "get_payment", lambda pid: _payment())
    monkeypatch.setattr(admin, "mark_payment_cancelled", lambda pid: True)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-4")

    _run(admin.on_callback({"payload": "admin_pay_no:42", "user": {"user_id": ADMIN_USER_ID}}, api))

    assert audit.ACTION_PAYMENT_CANCELLED in [a[1] for a in logged]
    assert SELLER_ID in [c.kwargs.get("user_id") for c in api.send_message.await_args_list]


def test_payment_card_keyboard():
    payloads = _payloads(kb_payment_card(42))
    assert {"admin_pay_ok:42", "admin_pay_no:42"} <= payloads


# ==================== Уведомление провайдера ====================

def _patch_models(monkeypatch, payment, *, succeeded=True):
    monkeypatch.setattr(models, "get_payment_by_external_id", lambda ext: payment)
    monkeypatch.setattr(models, "mark_payment_succeeded", lambda pid: succeeded)
    activated = []
    monkeypatch.setattr(models, "activate_promotion", lambda lid, days: activated.append((lid, days)))
    return activated


def test_provider_notification_activates_promotion(monkeypatch):
    import bot

    activated = _patch_models(monkeypatch, _payment())
    api = AsyncMock()

    _run(bot.process_payment_notification(
        api, "yoomoney",
        {"notification_type": "p2p-incoming", "label": "p-abc", "withdraw_amount": "199.00"},
    ))

    assert activated == [(LISTING_ID, 7)]
    assert SELLER_ID in [c.kwargs.get("user_id") for c in api.send_message.await_args_list]


def test_provider_notification_amount_mismatch_ignored(monkeypatch):
    import bot

    activated = _patch_models(monkeypatch, _payment())
    api = AsyncMock()

    _run(bot.process_payment_notification(
        api, "yoomoney",
        {"notification_type": "p2p-incoming", "label": "p-abc", "withdraw_amount": "1.00"},
    ))

    assert activated == []


def test_provider_check_order_is_ignored(monkeypatch):
    import bot

    activated = _patch_models(monkeypatch, _payment())
    api = AsyncMock()

    _run(bot.process_payment_notification(
        api, "yookassa", {"action": "checkOrder", "invoiceId": "p-abc", "orderSumAmount": "199.00"},
    ))

    assert activated == []


def test_provider_notification_unknown_label_ignored(monkeypatch):
    import bot

    activated = _patch_models(monkeypatch, None)
    api = AsyncMock()

    _run(bot.process_payment_notification(
        api, "yoomoney",
        {"notification_type": "p2p-incoming", "label": "unknown", "withdraw_amount": "199.00"},
    ))

    assert activated == []


# ==================== payment.canceled и страница возврата ====================

def _cancelled_notification(payment_id="42", external_id="yk-1") -> dict:
    return {
        "type": "notification", "event": "payment.canceled",
        "object": {
            "id": external_id, "status": "canceled",
            "amount": {"value": "199.00", "currency": "RUB"},
            "metadata": {"payment_id": payment_id},
        },
    }


def test_canceled_payment_closes_request_and_warns_seller(monkeypatch):
    """Иначе заявка висела бы «ждёт оплаты» вечно, а объявление — вне очереди."""
    import bot
    from utils import billing

    monkeypatch.setattr(models, "get_payment", lambda pid: _payment())
    monkeypatch.setattr(models, "get_payment_by_external_id", lambda ext: _payment())
    monkeypatch.setattr(models, "mark_payment_cancelled", lambda pid: True)
    monkeypatch.setattr(models, "get_listing", lambda lid: _listing())

    async def canceled(external_id):
        return {"id": external_id, "status": "canceled"}

    monkeypatch.setattr(payments, "fetch_yookassa_payment", canceled)
    api = AsyncMock()
    warnings = []

    async def fake_warning(api_, uid, text):
        warnings.append((uid, text))
        return True

    monkeypatch.setattr(bot.notify, "send_warning", fake_warning)

    _run(bot.process_payment_notification(api, "yookassa", _cancelled_notification()))

    assert warnings and warnings[0][0] == SELLER_ID
    assert "не прошла" in warnings[0][1]
    assert "продвижение" in warnings[0][1].lower() or "размещения" in warnings[0][1].lower()


def test_forged_cancel_notification_is_ignored(monkeypatch):
    """Тело уведомления не подписано: без подтверждения из API отмену не применяем."""
    import bot

    monkeypatch.setattr(models, "get_payment", lambda pid: _payment())
    monkeypatch.setattr(models, "get_payment_by_external_id", lambda ext: _payment())
    marked = []
    monkeypatch.setattr(models, "mark_payment_cancelled", lambda pid: marked.append(pid))

    async def still_pending(external_id):
        return {"id": external_id, "status": "pending"}

    monkeypatch.setattr(payments, "fetch_yookassa_payment", still_pending)
    api = AsyncMock()

    _run(bot.process_payment_notification(api, "yookassa", _cancelled_notification()))

    assert marked == [], "поддельная отмена не должна закрывать заявку"


def test_canceled_placement_returns_listing_to_moderation(monkeypatch):
    from utils import billing

    monkeypatch.setattr(models, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(models, "mark_payment_cancelled", lambda pid: True)
    statuses = []
    monkeypatch.setattr(
        models, "set_listing_channel_status",
        lambda lid, cid, status: statuses.append((lid, cid, status)),
    )

    text = _run(billing.apply_failed_payment(
        AsyncMock(), _payment(kind="placement", channel_id=-100)
    ))

    assert statuses == [(LISTING_ID, -100, "pending")]
    assert "в очередь модерации" in text


def test_canceled_for_closed_request_does_nothing(monkeypatch):
    from utils import billing

    monkeypatch.setattr(models, "mark_payment_cancelled", lambda pid: False)
    statuses = []
    monkeypatch.setattr(models, "set_listing_channel_status", lambda *a: statuses.append(a))

    text = _run(billing.apply_failed_payment(AsyncMock(), _payment()))

    assert statuses == []
    assert "уже закрыта" in text


def test_canceled_unknown_payment_is_ignored(monkeypatch):
    import bot

    monkeypatch.setattr(models, "get_payment", lambda pid: None)
    monkeypatch.setattr(models, "get_payment_by_external_id", lambda ext: None)
    marked = []
    monkeypatch.setattr(models, "mark_payment_cancelled", lambda pid: marked.append(pid))

    _run(bot.process_payment_notification(AsyncMock(), "yookassa", _cancelled_notification()))

    assert marked == []


def _pay_request(result: str, username: str = "city_market_bot"):
    import types

    api = AsyncMock()
    api.get_username = AsyncMock(return_value=username)
    return types.SimpleNamespace(match_info={"result": result}, app={"max_api": api})


def test_success_page_links_back_to_the_bot():
    import bot

    resp = _run(bot.handle_pay_result(_pay_request("success")))

    assert "Оплата получена" in resp.text
    assert "https://max.ru/city_market_bot" in resp.text


def test_fail_page_links_back_to_the_bot():
    import bot

    resp = _run(bot.handle_pay_result(_pay_request("fail")))

    assert "Оплата не завершена" in resp.text
    assert "https://max.ru/city_market_bot" in resp.text
