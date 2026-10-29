"""Платное размещение в разделах канала.

Логика: владелец канала задаёт цену на раздел, продавец платит за размещение
**после** одобрения модератором, деньги копятся в начислениях канала, админ
выплачивает владельцу сумму за вычетом своей доли.
"""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.moderator as mod
import handlers.publishing as publishing
import models
import utils.billing as billing
from keyboards import kb_payment_card, kb_payout_card, kb_placement_prices
from utils import fsm

SELLER_ID = 900
ADMIN_ID = 1
CHANNEL_ID = -100
LISTING_ID = 77
CATEGORY_ID = 12


def _run(coro):
    return asyncio.run(coro)


def _listing(**kwargs) -> dict:
    row = {
        "listing_id": LISTING_ID,
        "seller_id": SELLER_ID,
        "title": "Уборка снега",
        "category_id": CATEGORY_ID,
        "price": 2500,
        "contact_info": "+79384044419",
        "status": "pending",
    }
    row.update(kwargs)
    return row


def _payment(**kwargs) -> dict:
    row = {
        "payment_id": 42, "listing_id": LISTING_ID, "user_id": SELLER_ID,
        "amount": Decimal("200"), "days": 0, "status": "pending",
        "kind": "placement", "channel_id": CHANNEL_ID, "category_id": CATEGORY_ID,
        "approved_by": 555,
    }
    row.update(kwargs)
    return row


def _payloads(kb: dict) -> set[str]:
    return {
        button.get("payload") or button.get("url") or button.get("text")
        for row in kb["payload"]["buttons"] for button in row
    }


# ==================== Гейт оплаты ====================

def _gate_env(monkeypatch, price):
    monkeypatch.setattr(models, "find_placement_price", lambda cid, cat: price)
    monkeypatch.setattr(models, "get_pending_placement_payment", lambda lid, cid: None)
    created = []
    monkeypatch.setattr(
        models, "create_payment",
        lambda **kw: created.append(kw) or 42,
    )
    statuses = []
    monkeypatch.setattr(
        publishing, "set_listing_channel_status",
        lambda lid, cid, status: statuses.append((lid, cid, status)),
    )
    monkeypatch.setattr(publishing, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(models, "get_channel", lambda cid: {"title": "Барахолка", "city": "Москва"})
    return created, statuses


def test_free_section_needs_no_payment(monkeypatch):
    created, statuses = _gate_env(monkeypatch, None)
    api = AsyncMock()

    gate = _run(publishing.requires_payment(api, _listing(), CHANNEL_ID, 555))

    assert gate["needed"] is False
    assert created == [] and statuses == []
    api.send_message.assert_not_awaited()


def test_paid_section_creates_request_and_waits(monkeypatch, fake_redis):
    created, statuses = _gate_env(monkeypatch, Decimal("200"))
    fsm.clear(ADMIN_ID)
    api = AsyncMock()

    gate = _run(publishing.requires_payment(api, _listing(), CHANNEL_ID, 555))

    assert gate == {"needed": True, "price": Decimal("200"), "payment_id": 42}
    # объявление уходит из очереди модерации в ожидание оплаты
    assert statuses == [(LISTING_ID, CHANNEL_ID, "awaiting_payment")]
    assert created and created[0]["kind"] == "placement"
    assert created[0]["channel_id"] == CHANNEL_ID
    assert created[0]["approved_by"] == 555
    # продавец получает заявку с кнопкой оплаты
    seller_call = [c for c in api.send_message.await_args_list
                   if c.kwargs.get("user_id") == SELLER_ID]
    assert seller_call
    assert "pay:42" in _payloads(seller_call[0].kwargs["attachments"][0])


def test_existing_request_is_not_duplicated(monkeypatch, fake_redis):
    created, _statuses = _gate_env(monkeypatch, Decimal("200"))
    monkeypatch.setattr(
        models, "get_pending_placement_payment", lambda lid, cid: {"payment_id": 7}
    )
    fsm.clear(ADMIN_ID)

    gate = _run(publishing.requires_payment(AsyncMock(), _listing(), CHANNEL_ID, 555))

    assert gate["payment_id"] == 7
    assert created == []


# ==================== Оплата: публикация ====================

def test_paid_placement_publishes_after_payment(monkeypatch):
    monkeypatch.setattr(models, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(models, "get_channel", lambda cid: {"title": "Барахолка"})
    published = []

    async def fake_publish(api, listing_id, channel_id, moderator_id=None):
        published.append((listing_id, channel_id, moderator_id))
        return {"ok": True, "mid": "m-1", "error": ""}

    monkeypatch.setattr("handlers.publishing.publish_listing_to_channel", fake_publish)

    text = _run(billing.apply_successful_payment(AsyncMock(), _payment()))

    assert published == [(LISTING_ID, CHANNEL_ID, 555)]
    assert "опубликовано" in text and "Барахолка" in text


def test_failed_publication_is_reported_to_admin(monkeypatch):
    monkeypatch.setattr(models, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(models, "get_channel", lambda cid: {"title": "Барахолка"})

    async def fake_publish(api, listing_id, channel_id, moderator_id=None):
        return {"ok": False, "mid": None, "error": "MAX недоступен"}

    monkeypatch.setattr("handlers.publishing.publish_listing_to_channel", fake_publish)
    notify_admin = AsyncMock(return_value=None)
    monkeypatch.setattr(billing, "_notify_admin", notify_admin)

    text = _run(billing.apply_successful_payment(AsyncMock(), _payment()))

    assert notify_admin.await_count == 1
    assert "MAX недоступен" in notify_admin.await_args.args[1]
    assert "не удалось" in text


def test_owner_is_notified_about_new_paid_placement(monkeypatch):
    """Владельцу приятно видеть, что канал зарабатывает: плашка без кнопок."""
    monkeypatch.setattr(models, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(models, "get_channel", lambda cid: {
        "title": "Барахолка", "owner_user_id": 321, "owner_share_percent": 80,
    })
    monkeypatch.setattr(models, "get_channel_accrual", lambda cid: {
        "accrued": Decimal("600"), "owner_share_percent": 80, "payments_count": 3,
    })

    async def fake_publish(api, listing_id, channel_id, moderator_id=None):
        return {"ok": True, "mid": "m-1", "error": ""}

    monkeypatch.setattr("handlers.publishing.publish_listing_to_channel", fake_publish)
    api = AsyncMock()

    _run(billing.apply_successful_payment(api, _payment()))

    to_owner = [c for c in api.send_message.await_args_list
                if c.kwargs.get("user_id") == 321]
    assert to_owner, "владелец канала должен получить плашку"
    text = to_owner[0].kwargs["text"]
    assert "Новое платное размещение" in text
    assert "200 ₽" in text and "480 ₽" in text, "600 ₽ при доле 80% = 480 ₽"
    # без кнопок: это информация, а не действие
    assert not to_owner[0].kwargs.get("attachments")


def test_promotion_payment_still_activates(monkeypatch):
    monkeypatch.setattr(models, "get_listing", lambda lid: _listing())
    activated = []
    monkeypatch.setattr(models, "activate_promotion", lambda lid, days: activated.append((lid, days)))
    monkeypatch.setattr("handlers.seller._sync_channel_posts", AsyncMock(return_value=1))

    text = _run(billing.apply_successful_payment(
        AsyncMock(), _payment(kind="promotion", days=7, channel_id=None)
    ))

    assert activated == [(LISTING_ID, 7)]
    assert "7 дн" in text


# ==================== Модератор: одобрение ====================

def test_moderator_does_not_publish_paid_listing(monkeypatch, fake_redis):
    fsm.clear(555)
    fsm.set_msg_id(555, "m-9")
    fsm.update_data(555, current_listing_id=LISTING_ID)
    monkeypatch.setattr(mod, "claim_listing_for_channel", lambda lid, cid: True)
    monkeypatch.setattr(mod, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(mod, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(mod, "get_listings_for_moderation", lambda cid, limit=1: [])

    async def fake_gate(api, listing, channel_id, moderator_id=None):
        return {"needed": True, "price": Decimal("200"), "payment_id": 42}

    monkeypatch.setattr(mod, "requires_payment", fake_gate)
    monkeypatch.setattr(mod, "publish_listing_to_channel", AsyncMock(return_value={"ok": True}))
    api = AsyncMock()

    _run(mod._approve(555, api, "m-9", CHANNEL_ID))

    api.send_message.assert_not_awaited(), "в канал ничего не публикуется"
    text = api.update_message.await_args.args[1]
    assert "платное" in text and "200" in text


# ==================== Владелец: цена раздела ====================

def test_owner_sees_price_screen(monkeypatch, fake_redis):
    monkeypatch.setattr(mod, "get_moderator_channels", lambda uid: [
        {"channel_id": CHANNEL_ID, "title": "Барахолка", "city": "Москва", "is_paused": False},
    ])
    monkeypatch.setattr(mod, "is_channel_owner", lambda uid, cid: True)
    monkeypatch.setattr(mod, "is_moderator_of", lambda uid, cid: True)
    monkeypatch.setattr(mod, "get_channel", lambda cid: {
        "channel_id": CHANNEL_ID, "title": "Барахолка", "city": "Москва", "is_paused": False,
    })
    monkeypatch.setattr(mod, "get_channel_placement_prices", lambda cid: [
        {"category_id": CATEGORY_ID, "price": Decimal("200"), "name": "Уборка", "emoji": "❄️"},
    ])
    monkeypatch.setattr(mod, "get_channel_accrual", lambda cid: {
        "accrued": Decimal("400"), "payments_count": 2, "owner_share_percent": 80,
    })
    api = AsyncMock()
    fsm.clear(555)
    fsm.set_msg_id(555, "m-10")
    fsm.update_data(555, mod_channel_id=CHANNEL_ID)

    _run(mod.on_callback({"payload": "mod_prices", "user": {"user_id": 555}}, api))

    text = api.update_message.await_args.args[1]
    assert "200" in text and "Уборка" in text
    assert "К выплате" in text and "320" in text, "400 ₽ при доле 80% = 320 ₽"
    kb = api.update_message.await_args.kwargs["attachments"][0]
    assert f"mod_price_del:{CATEGORY_ID}" in _payloads(kb)


def test_owner_enters_price_and_it_is_saved(monkeypatch, fake_redis):
    saved = []
    monkeypatch.setattr(mod, "is_channel_owner", lambda uid, cid: True)
    monkeypatch.setattr(mod, "set_placement_price", lambda cid, cat, price: saved.append((cid, cat, price)))
    monkeypatch.setattr(mod, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(mod, "get_channel", lambda cid: {
        "channel_id": CHANNEL_ID, "title": "Барахолка", "city": "Москва", "is_paused": False,
    })
    monkeypatch.setattr(mod, "get_channel_placement_prices", lambda cid: [])
    monkeypatch.setattr(mod, "get_channel_accrual", lambda cid: {"accrued": 0, "payments_count": 0})
    api = AsyncMock()
    fsm.clear(555)
    fsm.set_msg_id(555, "m-11")
    fsm.set_state(555, mod.S.MOD_PLACE_PRICE)
    fsm.update_data(555, channel_id=CHANNEL_ID, price_category_id=CATEGORY_ID)

    _run(mod.on_message({"sender": {"user_id": 555}, "body": {"text": " 200 "}}, api))

    assert saved == [(CHANNEL_ID, CATEGORY_ID, 200)]
    assert fsm.get_state(555)[0] == mod.S.IDLE


def test_owner_cannot_set_price_on_foreign_channel(monkeypatch, fake_redis):
    saved = []
    monkeypatch.setattr(mod, "is_channel_owner", lambda uid, cid: False)
    monkeypatch.setattr(mod, "set_placement_price", lambda *a: saved.append(a))
    api = AsyncMock()
    fsm.clear(555)
    fsm.set_msg_id(555, "m-12")
    fsm.set_state(555, mod.S.MOD_PLACE_PRICE)
    fsm.update_data(555, channel_id=CHANNEL_ID, price_category_id=CATEGORY_ID)

    _run(mod.on_message({"sender": {"user_id": 555}, "body": {"text": "200"}}, api))

    assert saved == []


def test_price_keyboard_lists_sections():
    kb = kb_placement_prices([
        {"category_id": 1, "price": Decimal("200"), "name": "Уборка", "emoji": "❄️"},
    ])
    payloads = _payloads(kb)
    assert "mod_price_del:1" in payloads and "mod_price_add" in payloads


# ==================== Админ: начисления и выплаты ====================

def _payout_env(monkeypatch, accrual):
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_channel_accrual", lambda cid: accrual)
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(admin, "list_pending_payments", lambda limit=10: [])


def test_admin_payout_screen_counts_owner_share(monkeypatch, fake_redis):
    _payout_env(monkeypatch, {
        "title": "Барахолка", "city": "Москва", "accrued": Decimal("1000"),
        "payments_count": 5, "owner_share_percent": 80, "owner_user_id": SELLER_ID,
    })
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-1")

    _run(admin._render_payout_card(ADMIN_ID, api, "a-1", CHANNEL_ID))

    text = api.update_message.await_args.args[1]
    assert "1\u00a0000 ₽" in text and "800 ₽" in text and "80%" in text


def test_admin_payout_marks_payments_paid(monkeypatch, fake_redis):
    _payout_env(monkeypatch, {
        "title": "Барахолка", "city": "Москва", "accrued": Decimal("1000"),
        "payments_count": 5, "owner_share_percent": 80, "owner_user_id": SELLER_ID,
    })
    paid = []
    monkeypatch.setattr(
        admin, "create_channel_payout",
        lambda cid, percent, by, tax=None: paid.append((cid, percent, by)) or {
            "payout_id": 3, "amount": Decimal("800"), "gross": Decimal("1000"),
            "payments_count": 5, "owner_share_percent": percent,
            "channel_id": cid, "created_at": None, "tax_percent": tax or 0,
            "breakdown": admin.payout_breakdown(Decimal("1000"), percent, tax or 0),
        },
    )
    monkeypatch.setattr(admin, "list_channel_accruals", lambda: [])
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-2")

    _run(admin._pay_out_channel(ADMIN_ID, api, "a-2", CHANNEL_ID))

    assert paid == [(CHANNEL_ID, 80, ADMIN_ID)]
    seller_call = [c for c in api.send_message.await_args_list
                   if c.kwargs.get("user_id") == SELLER_ID]
    assert seller_call and "Выплата" in seller_call[0].kwargs["text"]


def test_admin_percent_is_saved(monkeypatch, fake_redis):
    _payout_env(monkeypatch, {
        "title": "Барахолка", "city": "Москва", "accrued": Decimal("0"),
        "payments_count": 0, "owner_share_percent": 100,
    })
    saved = []
    monkeypatch.setattr(admin, "set_channel_owner_share", lambda cid, pct: saved.append((cid, pct)))
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-3")
    fsm.set_state(ADMIN_ID, admin.S.ADMIN_PAYOUT_PERCENT)
    fsm.update_data(ADMIN_ID, payout_channel_id=CHANNEL_ID)

    _run(admin.on_message({"sender": {"user_id": ADMIN_ID}, "body": {"text": "75%"}}, api))

    assert saved == [(CHANNEL_ID, 75)]


def test_payout_card_hides_pay_button_without_debt():
    assert "admin_payout_pay:5" in _payloads(kb_payout_card(5, True))
    assert "admin_payout_pay:5" not in _payloads(kb_payout_card(5, False))


# ==================== Платёж: карточка и клавиатура ====================

def test_payment_card_shows_placement(monkeypatch, fake_redis):
    _payout_env(monkeypatch, {})
    monkeypatch.setattr(admin, "get_payment", lambda pid: _payment())
    monkeypatch.setattr(admin, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(admin, "get_channel", lambda cid: {"title": "Барахолка", "city": "Москва"})
    api = AsyncMock()
    fsm.clear(ADMIN_ID)
    fsm.set_msg_id(ADMIN_ID, "a-4")

    _run(admin._render_payment_card(ADMIN_ID, api, "a-4", 42))

    text = api.update_message.await_args.args[1]
    assert "Размещение в канале" in text and "Барахолка" in text
    assert "Разово" in text


def test_payment_card_keyboard():
    """В карточке оплаты остались только переходы: подтверждает её ЮKassa."""
    payloads = _payloads(kb_payment_card(42))

    assert not any(p.startswith("admin_pay_ok") for p in payloads)
    assert not any(p.startswith("admin_pay_no") for p in payloads)
    assert {"admin_payments", "admin_paylog"} <= payloads
