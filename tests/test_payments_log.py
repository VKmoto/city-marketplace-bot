"""Таблица оплат в админке: суммы, статусы и почта для чека."""
import asyncio
import datetime
from unittest.mock import AsyncMock

import handlers.admin as admin
from config import ADMIN_USER_ID
from utils import fsm


def _run(coro):
    return asyncio.run(coro)


def _setup(monkeypatch):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: None)


def test_payment_log_line_has_amount_kind_status_and_email():
    from keyboards import payment_log_line

    line = payment_log_line({
        "payment_id": 42, "amount": 99, "kind": "promotion",
        "status": "succeeded", "email": "buyer@mail.ru",
        "created_at": datetime.datetime(2026, 10, 29, 12, 34),
    })

    assert "29.10" in line
    assert "12:34" not in line, "время не выводим — строка должна влезать в кнопку"
    assert "99 ₽" in line
    assert "выделение" in line
    assert "✅" in line, "оплаченная заявка отмечена"
    assert "buyer@mail.ru" in line


def test_payment_log_line_marks_missing_email():
    from keyboards import payment_log_line

    line = payment_log_line({
        "payment_id": 41, "amount": 299, "kind": "pin",
        "status": "pending", "email": None,
    })

    assert "📭" in line, "адреса нет — сразу видно, что чек отправить некуда"
    assert "закреп" in line
    assert "⏳" in line


def test_payment_log_button_is_short():
    from keyboards import payment_log_button

    label = payment_log_button({
        "payment_id": 42, "amount": 1990, "kind": "placement",
        "status": "succeeded", "email": "buyer@mail.ru",
        "created_at": datetime.datetime(2026, 10, 29, 12, 34),
    })

    assert "12:34" not in label, "время убрано"
    assert label.startswith("29.10 📧"), "после даты — признак почты"
    assert len(label) <= 32, f"подпись должна влезать целиком: {label!r}"


def test_payment_log_button_marks_missing_email():
    from keyboards import payment_log_button

    label = payment_log_button({
        "payment_id": 41, "amount": 299, "kind": "pin",
        "status": "pending", "email": None,
    })

    assert "📭" in label


def test_admin_payments_log_shows_rows(monkeypatch, fake_redis):
    _setup(monkeypatch)
    rows = [
        {"payment_id": 42, "amount": 99, "kind": "promotion", "status": "succeeded",
         "email": "buyer@mail.ru",
         "created_at": datetime.datetime(2026, 10, 29, 12, 34)},
        {"payment_id": 41, "amount": 299, "kind": "pin", "status": "pending",
         "email": None,
         "created_at": datetime.datetime(2026, 10, 28, 9, 5)},
    ]
    monkeypatch.setattr(admin, "get_payments_log", lambda limit=8, offset=0: rows)
    monkeypatch.setattr(admin, "count_payments", lambda: 2)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-9")

    _run(admin.on_callback(
        {"payload": "admin_paylog", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    text = api.update_message.await_args.args[1]
    kb = api.update_message.await_args.kwargs["attachments"][0]
    labels = " ".join(b["text"] for row in kb["payload"]["buttons"] for b in row)
    assert "buyer@mail.ru" in text, "адрес есть в тексте таблицы"
    assert "📧" in labels, "а в кнопке — только признак почты"
    assert "99 ₽" in labels and "299 ₽" in labels
    assert "из 2" in text


def test_admin_payments_log_pages_older_records(monkeypatch, fake_redis):
    _setup(monkeypatch)
    seen = {}

    def fake_log(limit=8, offset=0):
        seen["offset"] = offset
        return [
            {"payment_id": 10, "amount": 99, "kind": "promotion",
             "status": "succeeded", "email": "a@b.ru", "created_at": None}
            for _ in range(8)
        ]

    monkeypatch.setattr(admin, "get_payments_log", fake_log)
    monkeypatch.setattr(admin, "count_payments", lambda: 40)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-10")

    _run(admin.on_callback(
        {"payload": "admin_paylog:8", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    assert seen["offset"] == 8, "кнопка «Старее» листает дальше"


def test_payments_screen_has_a_way_into_the_log(monkeypatch, fake_redis):
    from keyboards import kb_payments

    payloads = {
        b["payload"] for row in kb_payments([])["payload"]["buttons"] for b in row
    }

    assert "admin_paylog" in payloads


def test_empty_payments_screen_still_offers_the_table(monkeypatch, fake_redis):
    """Нет заявок — экран всё равно остаётся: иначе в таблицу оплат не попасть."""
    _setup(monkeypatch)
    monkeypatch.setattr(admin, "list_pending_payments", lambda limit=10: [])
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-11")

    _run(admin.on_callback(
        {"payload": "admin_payments", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    text = api.update_message.await_args.args[1]
    kb = api.update_message.await_args.kwargs["attachments"][0]
    payloads = {b["payload"] for row in kb["payload"]["buttons"] for b in row}
    assert "Заявок на оплату нет" in text
    assert "admin_paylog" in payloads, "кнопка «Все оплаты» на месте"


def test_empty_log_screen_stays_on_the_screen(monkeypatch, fake_redis):
    _setup(monkeypatch)
    monkeypatch.setattr(admin, "get_payments_log", lambda limit=8, offset=0: [])
    monkeypatch.setattr(admin, "count_payments", lambda: 0)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "a-12")

    _run(admin.on_callback(
        {"payload": "admin_paylog", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    text = api.update_message.await_args.args[1]
    kb = api.update_message.await_args.kwargs["attachments"][0]
    payloads = {b["payload"] for row in kb["payload"]["buttons"] for b in row}
    assert "Записей нет" in text
    assert "admin_payments" in payloads, "есть куда вернуться"
