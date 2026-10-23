"""Тесты жалоб на объявления, авто-паузы и блокировки продавца."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
import handlers.seller as seller
from config import ADMIN_USER_ID
from keyboards import kb_catalog_listing, kb_report_reasons, kb_report_card, kb_user_card
from models import REPORT_REASONS
from utils import audit, fsm

LISTING_ID = 5
SELLER_ID = 900
REPORTER_ID = 700


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb) -> set:
    return {btn["payload"] for row in kb["payload"]["buttons"] for btn in row}


def _listing(**kwargs) -> dict:
    base = {"listing_id": LISTING_ID, "title": "Велосипед", "status": "active",
            "seller_id": SELLER_ID}
    base.update(kwargs)
    return base


def _buyer_setup(monkeypatch, *, created=True, reports=1, paused=2, channels=(10, 20)):
    monkeypatch.setattr(buyer, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(buyer, "create_report", lambda *a, **k: created)
    monkeypatch.setattr(buyer, "count_new_reports", lambda lid: reports)
    monkeypatch.setattr(buyer, "get_listing_channel_ids", lambda lid: list(channels))
    paused_calls = []
    monkeypatch.setattr(buyer, "pause_listing",
                        lambda lid, reason=None: paused_calls.append((lid, reason)) or paused)
    logged = []
    monkeypatch.setattr(buyer, "log_action", lambda *a, **k: logged.append(a))
    staff = []

    async def fake_staff(api, channel_id, text, attachments=None, skip_user_id=None):
        staff.append((channel_id, skip_user_id))
        return 1

    monkeypatch.setattr(buyer.notify, "notify_channel_staff", fake_staff)
    return paused_calls, logged, staff


# ==================== Клавиатуры ====================

def test_catalog_card_has_report_button():
    assert f"report:{LISTING_ID}" in _payloads(kb_catalog_listing(LISTING_ID))


def test_report_reasons_keyboard_lists_every_reason():
    payloads = _payloads(kb_report_reasons(LISTING_ID, REPORT_REASONS))
    for code in REPORT_REASONS:
        assert f"reportr:{LISTING_ID}:{code}" in payloads


def test_report_card_keyboard_has_decisions():
    payloads = _payloads(kb_report_card(LISTING_ID, SELLER_ID))
    assert {"admin_rep_restore:5", "admin_rep_delete:5", "admin_user_block:900"} <= payloads


def test_user_card_toggles_action():
    assert "admin_user_block:5" in _payloads(kb_user_card(5, is_blocked=False))
    assert "admin_user_unblock:5" in _payloads(kb_user_card(5, is_blocked=True))


def test_reports_keyboard_respects_max_rows():
    from keyboards import kb_reports

    rows = [{"report_id": i, "listing_title": f"Объявление {i}"} for i in range(100)]
    buttons = kb_reports(rows)["payload"]["buttons"]
    assert len(buttons) <= 30
    assert sum(len(r) for r in buttons) <= 210


# ==================== Жалоба покупателя ====================

def test_report_screen_shows_reasons(monkeypatch, fake_redis):
    _buyer_setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(REPORTER_ID)
    fsm.set_msg_id(REPORTER_ID, "m-1")

    _run(buyer.on_callback({"payload": f"report:{LISTING_ID}",
                            "user": {"user_id": REPORTER_ID}}, api))

    text = api.update_message.await_args.args[1]
    assert "жалуешься" in text and "Велосипед" in text


def test_report_is_created_and_logged(monkeypatch, fake_redis):
    paused_calls, logged, _ = _buyer_setup(monkeypatch, reports=1)
    created = []
    monkeypatch.setattr(buyer, "create_report",
                        lambda *a, **k: created.append((a, k)) or True)
    api = AsyncMock()
    fsm.clear(REPORTER_ID)
    fsm.set_msg_id(REPORTER_ID, "m-2")

    _run(buyer.on_callback({"payload": f"reportr:{LISTING_ID}:spam",
                            "user": {"user_id": REPORTER_ID}}, api))

    assert created and created[0][0][:3] == (LISTING_ID, REPORTER_ID, "spam")
    assert logged and logged[0][1] == audit.ACTION_REPORT_CREATED
    assert paused_calls == []          # порог не достигнут


def test_second_report_from_same_user_is_ignored(monkeypatch, fake_redis):
    _, logged, _ = _buyer_setup(monkeypatch, created=False)
    api = AsyncMock()
    fsm.clear(REPORTER_ID)
    fsm.set_msg_id(REPORTER_ID, "m-3")

    _run(buyer.on_callback({"payload": f"reportr:{LISTING_ID}:fraud",
                            "user": {"user_id": REPORTER_ID}}, api))

    assert "уже жаловался" in api.update_message.await_args.args[1]
    assert logged == []


def test_three_reports_hide_listing_and_notify(monkeypatch, fake_redis):
    paused_calls, logged, staff = _buyer_setup(monkeypatch, reports=3)
    api = AsyncMock()
    fsm.clear(REPORTER_ID)
    fsm.set_msg_id(REPORTER_ID, "m-4")

    _run(buyer.on_callback({"payload": f"reportr:{LISTING_ID}:fraud",
                            "user": {"user_id": REPORTER_ID}}, api))

    assert len(paused_calls) == 1 and paused_calls[0][0] == LISTING_ID
    actions = [a[1] for a in logged]
    assert audit.ACTION_LISTING_AUTOPAUSE in actions
    # уведомлены модераторы обоих каналов (продавца пропускаем), админ и продавец
    assert [c[0] for c in staff] == [10, 20]
    assert all(c[1] == SELLER_ID for c in staff)
    recipients = [call.kwargs.get("user_id") for call in api.send_message.await_args_list]
    assert ADMIN_USER_ID in recipients and SELLER_ID in recipients


def test_two_reports_keep_listing_visible(monkeypatch, fake_redis):
    paused_calls, _, _ = _buyer_setup(monkeypatch, reports=2)
    api = AsyncMock()
    fsm.clear(REPORTER_ID)
    fsm.set_msg_id(REPORTER_ID, "m-5")

    _run(buyer.on_callback({"payload": f"reportr:{LISTING_ID}:other",
                            "user": {"user_id": REPORTER_ID}}, api))

    assert paused_calls == []


# ==================== Админ: разбор жалоб ====================

def _admin_setup(monkeypatch):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    logged = []
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: logged.append(a))
    return logged


def _report_row(**kwargs) -> dict:
    row = {
        "report_id": 1, "listing_id": LISTING_ID, "reporter_id": REPORTER_ID,
        "reporter_username": "Пётр", "reason": "spam", "comment": "Спам или реклама",
        "listing_title": "Велосипед", "seller_id": SELLER_ID, "listing_status": "paused",
    }
    row.update(kwargs)
    return row


def test_admin_sees_new_reports(monkeypatch, fake_redis):
    _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "get_new_reports", lambda limit=10: [_report_row()])
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-1")

    _run(admin.on_callback({"payload": "admin_reports", "user": {"user_id": ADMIN_USER_ID}}, api))

    text = api.update_message.await_args.args[1]
    assert "Жалобы (1)" in text
    payloads = {b["payload"] for r in api.update_message.await_args.kwargs["attachments"][0]
                ["payload"]["buttons"] for b in r}
    assert "admin_rep:1" in payloads


def test_admin_report_card_shows_details(monkeypatch, fake_redis):
    _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "get_report", lambda rid: _report_row())
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-2")

    _run(admin.on_callback({"payload": "admin_rep:1", "user": {"user_id": ADMIN_USER_ID}}, api))

    text = api.update_message.await_args.args[1]
    assert "Велосипед" in text and "Пётр" in text and "Спам" in text


def test_admin_restores_listing(monkeypatch, fake_redis):
    logged = _admin_setup(monkeypatch)
    restored, reviewed = [], []
    monkeypatch.setattr(admin, "restore_listing", lambda lid: restored.append(lid))
    monkeypatch.setattr(admin, "mark_listing_reports_reviewed",
                        lambda lid, uid: reviewed.append(lid))
    monkeypatch.setattr(admin, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(admin, "get_new_reports", lambda limit=10: [])
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-3")

    _run(admin.on_callback({"payload": f"admin_rep_restore:{LISTING_ID}",
                            "user": {"user_id": ADMIN_USER_ID}}, api))

    assert restored == [LISTING_ID] and reviewed == [LISTING_ID]
    assert audit.ACTION_LISTING_RESTORE in [a[1] for a in logged]
    assert SELLER_ID in [c.kwargs.get("user_id") for c in api.send_message.await_args_list]


def test_admin_deletes_listing(monkeypatch, fake_redis):
    logged = _admin_setup(monkeypatch)
    deleted = []
    monkeypatch.setattr(admin, "delete_listing", lambda lid: deleted.append(lid))
    monkeypatch.setattr(admin, "mark_listing_reports_reviewed", lambda lid, uid: 1)
    monkeypatch.setattr(admin, "get_listing", lambda lid: _listing())
    monkeypatch.setattr(admin, "get_new_reports", lambda limit=10: [])
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-4")

    _run(admin.on_callback({"payload": f"admin_rep_delete:{LISTING_ID}",
                            "user": {"user_id": ADMIN_USER_ID}}, api))

    assert deleted == [LISTING_ID]
    assert audit.ACTION_LISTING_DELETE in [a[1] for a in logged]


# ==================== Админ: блокировка продавца ====================

def test_admin_blocks_seller_and_hides_listings(monkeypatch, fake_redis):
    logged = _admin_setup(monkeypatch)
    blocked, paused = [], []
    monkeypatch.setattr(admin, "set_user_blocked", lambda uid, flag: blocked.append((uid, flag)))
    monkeypatch.setattr(admin, "pause_seller_listings",
                        lambda uid, reason=None: paused.append(uid) or 2)
    monkeypatch.setattr(admin, "get_user", lambda uid: {"user_id": uid, "is_blocked": True,
                                                        "username": "Вася", "role": "user"})
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-5")

    _run(admin.on_callback({"payload": f"admin_user_block:{SELLER_ID}",
                            "user": {"user_id": ADMIN_USER_ID}}, api))

    assert blocked == [(SELLER_ID, True)]
    assert paused == [SELLER_ID]
    assert audit.ACTION_SELLER_BLOCK in [a[1] for a in logged]
    assert SELLER_ID in [c.kwargs.get("user_id") for c in api.send_message.await_args_list]
    assert "заблокирован" in api.update_message.await_args.args[1]


def test_admin_unblocks_seller(monkeypatch, fake_redis):
    logged = _admin_setup(monkeypatch)
    blocked = []
    monkeypatch.setattr(admin, "set_user_blocked", lambda uid, flag: blocked.append((uid, flag)))
    monkeypatch.setattr(admin, "get_user", lambda uid: {"user_id": uid, "is_blocked": False,
                                                        "username": "Вася", "role": "user"})
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-6")

    _run(admin.on_callback({"payload": f"admin_user_unblock:{SELLER_ID}",
                            "user": {"user_id": ADMIN_USER_ID}}, api))

    assert blocked == [(SELLER_ID, False)]
    assert audit.ACTION_SELLER_UNBLOCK in [a[1] for a in logged]


def test_admin_user_lookup_by_id(monkeypatch, fake_redis):
    _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "get_user", lambda uid: {"user_id": uid, "is_blocked": False,
                                                        "username": "Вася", "role": "user"})
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-7")
    fsm.set_state(ADMIN_USER_ID, admin.S.ADMIN_USER_INPUT)

    _run(admin.on_message({"sender": {"user_id": ADMIN_USER_ID},
                           "body": {"text": str(SELLER_ID)}}, api))

    assert "Вася" in api.update_message.await_args.args[1]


def test_admin_user_lookup_rejects_garbage(monkeypatch, fake_redis):
    """Теперь принимаем и @username — «не число» значит «такого пользователя нет»."""
    _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "resolve_user_reference", lambda text: None)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-8")
    fsm.set_state(ADMIN_USER_ID, admin.S.ADMIN_USER_INPUT)

    _run(admin.on_message({"sender": {"user_id": ADMIN_USER_ID},
                           "body": {"text": "не число"}}, api))

    assert "Не нашёл такого пользователя" in api.update_message.await_args.args[1]


def test_admin_user_lookup_accepts_username(monkeypatch, fake_redis):
    """Админу достаточно @username — id бот уже знает из обращений человека."""
    _admin_setup(monkeypatch)
    monkeypatch.setattr(admin, "resolve_user_reference", lambda text: 555)
    monkeypatch.setattr(admin, "get_user", lambda uid: {
        "user_id": uid, "username": "seller1", "role": "user", "is_blocked": False,
    })
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-9")
    fsm.set_state(ADMIN_USER_ID, admin.S.ADMIN_USER_INPUT)

    _run(admin.on_message({"sender": {"user_id": ADMIN_USER_ID},
                           "body": {"text": "@seller1"}}, api))

    text = api.update_message.await_args.args[1]
    assert "555" in text and "seller1" in text


# ==================== Заблокированный продавец ====================

def test_blocked_seller_cannot_start_listing(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "is_user_blocked", lambda uid: True)
    called = []
    monkeypatch.setattr(seller, "can_create_listing", lambda uid: called.append(uid) or True)
    api = AsyncMock()
    fsm.clear(SELLER_ID)

    _run(seller.on_callback({"payload": "seller_start", "user": {"user_id": SELLER_ID},
                             "message": None}, api))

    text = api.send_message.await_args.kwargs["text"]
    assert "заблокирована" in text
    assert called == []


def test_blocked_seller_cannot_publish(monkeypatch, fake_redis):
    """Блокировка — плашка плюс список объявлений, а не экран с «Назад»."""
    monkeypatch.setattr(seller, "is_user_blocked", lambda uid: True)
    warning = []

    async def fake_warning(api, uid, text, keyboard=None):
        warning.append(text)
        return True

    monkeypatch.setattr(seller.notify, "send_warning", fake_warning)
    monkeypatch.setattr(seller, "_show_my_listings", AsyncMock())
    created = []
    monkeypatch.setattr(seller, "create_listing", lambda **kwargs: created.append(kwargs) or 1)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-9")
    fsm.update_data(SELLER_ID, selected_cities=[10], title="Велосипед",
                    contact_info="@vasya", price=100)

    _run(seller._publish_listing(SELLER_ID, api, "m-9"))

    assert created == []
    assert "заблокирована" in warning[0]
