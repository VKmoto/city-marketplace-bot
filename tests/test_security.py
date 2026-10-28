"""Безопасность: SQL-инъекции, проверка ввода, права, подделка платёжных уведомлений.

Эти тесты не «про функцию», а про границы: любое значение из чата должно попадать
в SQL отдельным параметром, а не склейкой строки, и не должно ломать поведение
(«%» в поиске, «1e400» в цене, подделанный callback).
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
import handlers.moderator as moderator
import handlers.seller as seller
import max_api
import models
from utils import fsm
from utils.search_parser import parse_search_query
from utils.validation import (
    DESCRIPTION_MAX,
    PRICE_MAX,
    QUERY_MAX,
    QUERY_WORDS_MAX,
    clean_query,
    clean_text,
    likeword,
    parse_price,
    payload_int,
    safe_int,
    valid_contact,
    valid_description,
    valid_title,
)

UID = 424242

ATTACKS = [
    "'; DROP TABLE listings; --",
    "' OR 1=1 --",
    "\" OR \"\"=\"",
    "1; DELETE FROM users",
    "%",
    "_",
    "\\",
    "%%%",
    "'; SELECT pg_sleep(10); --",
    "\x00\x01\x02",
    "a" * 5000,
]


def _run(coro):
    return asyncio.run(coro)


class _Cursor:
    """Курсор-шпион: пишет все запросы и параметры."""

    def __init__(self):
        self.calls = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.calls.append((str(sql), params))

    def fetchone(self):
        # Модели ждут RETURNING-значение (например, category_id), поэтому отдаём словарь
        return {"category_id": 1, "user_id": 1, "listing_id": 1}

    def fetchall(self):
        return []


class _Ctx:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *exc):
        return False


def _spy(monkeypatch):
    cur = _Cursor()
    monkeypatch.setattr(models, "db_cursor", lambda: _Ctx(cur))
    return cur


# ==================== SQL-инъекции ====================

def test_search_words_never_land_in_sql_text(monkeypatch):
    """Опасные строки должны уйти параметрами, а не склеиться с запросом.

    «%» и «_» здесь не проверяем: они встречаются в самом SQL как `%s`-плейсхолдеры.
    Что метки LIKE экранируются, проверяют отдельные тесты ниже.
    """
    cur = _spy(monkeypatch)
    attacks = [a for a in ATTACKS if a not in ("%", "_")]
    for attack in attacks[:6]:
        cur.calls.clear()
        models.search_listings_in_channel(
            10, None, [attack], None, limit=5, offset=0,
        )
        assert cur.calls, "запрос не выполнился"
        for sql, _params in cur.calls:
            assert attack not in sql, f"ввод попал в SQL: {attack!r}"
            assert "DROP TABLE" not in sql.upper()
            assert "PG_SLEEP" not in sql.upper()


def test_admin_text_inputs_are_parameterized(monkeypatch):
    cur = _spy(monkeypatch)
    models.add_category(ATTACKS[0])
    models.rename_category(1, ATTACKS[1])

    for sql, params in cur.calls:
        assert "DROP TABLE" not in sql.upper()
        assert ATTACKS[0] not in sql
        assert params, "значение должно передаваться параметром"


def test_dynamic_column_is_whitelisted():
    """Единственное место, где имя колонки идёт в SQL, — белый список."""
    try:
        models.update_listing_field(1, "title; DROP TABLE users", "x")
    except ValueError:
        pass
    else:
        raise AssertionError("недопустимое поле должно отклоняться")


def test_like_wildcards_are_escaped():
    """«%» из запроса — это текст, а не «найди всё»."""
    assert likeword("%") == "%\\%%"
    assert likeword("a_b") == "%a\\_b%"
    assert likeword("c\\d") == "%c\\\\d%"


def test_exclude_words_are_escaped_too():
    pattern = models._search_like("%")
    assert pattern.startswith("%\\%"), pattern


# ==================== Проверка ввода ====================

def test_price_rejects_non_numbers():
    for bad in ("1e400", "nan", "inf", "-inf", "-5", "12,34,56", "1 2 3abc", ""):
        value, error = parse_price(bad)
        assert value is None and error, f"принято значение {bad!r}"


def test_price_accepts_real_values():
    assert parse_price("1500")[0] == 1500.0
    assert parse_price("1 500,50 ₽")[0] == 1500.5
    assert parse_price("бесплатно")[0] == 0.0
    assert parse_price(str(PRICE_MAX + 1))[1], "слишком большая цена отклоняется"


def test_title_and_contact_limits():
    assert valid_title("ok")[1], "короткое название отклоняется"
    assert valid_title("а" * 101)[1], "длинное название отклоняется"
    assert valid_title("Велосипед")[0] == "Велосипед"
    assert valid_contact("1")[1]
    assert valid_contact("а" * 300)[1]


def test_phone_without_plus_is_normalized():
    """MAX отдаёт контакт из кнопки «Поделиться» цифрами без плюса."""
    assert valid_contact("79384044419")[0] == "+79384044419"
    assert valid_contact("89384044419")[0] == "+79384044419"
    assert valid_contact("9384044419")[0] == "+79384044419"
    assert valid_contact("8 938 404-44-19")[0] == "+79384044419"


def test_contact_with_text_or_plus_is_kept_as_is():
    """Чужой текст и уже отформатированный номер не переписываем."""
    assert valid_contact("+7 900 000-00-00")[0] == "+7 900 000-00-00"
    assert valid_contact("Марина, 8 938 404-44-19")[0] == "Марина, 8 938 404-44-19"
    assert valid_contact("только почта@пример.рф")[0] == "только почта@пример.рф"


def test_description_is_trimmed_to_limit():
    value, note = valid_description("я" * (DESCRIPTION_MAX + 50))
    assert len(value) == DESCRIPTION_MAX
    assert note


def test_control_and_invisible_chars_are_removed():
    dirty = "Про\x00дам\u200b гараж\u202e"
    assert clean_text(dirty) == "Продам гараж"


def test_search_query_is_capped():
    query = clean_query(" ".join(["слово"] * 50))
    words = query.split()
    assert len(words) <= QUERY_WORDS_MAX
    assert len(query) <= QUERY_MAX

    include, exclude = parse_search_query("а" * 500 + " -" + "б" * 500)
    assert all(len(w) <= 32 for w in include + exclude)


def test_price_parser_is_stable_on_garbage():
    assert safe_int("12abc") is None
    assert safe_int(" 42 ") == 42
    assert payload_int("admin_pay:abc") is None
    assert payload_int("admin_pay:") is None
    assert payload_int("admin_pay:17") == 17


# ==================== Права: чужие действия не проходят ====================

def test_non_admin_cannot_touch_admin_callbacks(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: False)
    monkeypatch.setattr(admin, "ADMIN_USER_ID", 1)
    called = []
    monkeypatch.setattr(admin, "list_pending_payments", lambda limit=10: called.append(1))
    api = AsyncMock()
    fsm.clear(UID)

    _run(admin.on_callback(
        {"payload": "admin_pay_ok:42", "user": {"user_id": UID}}, api
    ))

    assert called == [], "обычный пользователь не должен попадать в админку"


def test_moderator_cannot_charge_foreign_channel(monkeypatch, fake_redis):
    """Цену раздела меняет только владелец своего канала."""
    monkeypatch.setattr(moderator, "is_channel_owner", lambda uid, cid: False)
    monkeypatch.setattr(moderator, "get_moderator_channels", lambda uid: [
        {"channel_id": -100, "title": "Барахолка", "city": "Москва", "is_paused": False},
    ])
    monkeypatch.setattr(moderator, "is_moderator_of", lambda uid, cid: True)
    saved = []
    monkeypatch.setattr(moderator, "set_placement_price", lambda *a: saved.append(a))
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, moderator.S.MOD_PLACE_PRICE)
    fsm.update_data(UID, channel_id=-100, price_category_id=5)

    _run(moderator.on_message(
        {"sender": {"user_id": UID}, "body": {"text": "100"}}, api
    ))

    assert saved == []


def test_user_cannot_edit_foreign_listing(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": 999, "title": "Чужое", "status": "active",
    })
    updated = []
    monkeypatch.setattr(seller, "update_listing_field", lambda *a: updated.append(a))
    warnings = []

    async def fake_warning(api, uid, text):
        warnings.append(text)

    monkeypatch.setattr("utils.notify.send_warning", fake_warning)
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-2")
    fsm.set_state(UID, seller.S.SELLER_EDIT_TITLE)
    fsm.update_data(UID, edit_listing_id=5)

    _run(seller.on_edit_message(
        {"sender": {"user_id": UID}, "body": {"text": "Новое название"}}, api
    ))

    assert updated == [], "чужое объявление править нельзя"
    assert warnings


# ==================== Подделка платёжных уведомлений ====================

def test_payment_webhook_requires_secret(monkeypatch):
    """Без секрета вебхук отвечает 401, что бы там ни прислали."""
    import types as _types

    import bot as bot_module

    class Request:
        app = {}

    monkeypatch.setattr(bot_module, "verify_webhook_request", lambda request: False)
    request = _types.SimpleNamespace(app={})

    resp = _run(bot_module.handle_webhook(request))
    assert resp.status == 401


def test_successful_payment_requires_api_confirmation(monkeypatch):
    """Тело уведомления не доверяем: статус проверяем в API."""
    import bot as bot_module
    from utils import payments

    monkeypatch.setattr(models, "get_payment", lambda pid: {
        "payment_id": 1, "listing_id": 5, "user_id": UID, "amount": 100,
        "days": 7, "kind": "promotion", "channel_id": None,
    })
    applied = []
    monkeypatch.setattr(models, "mark_payment_succeeded", lambda pid: applied.append(pid))

    async def not_succeeded(external_id):
        return {"id": external_id, "status": "pending"}

    monkeypatch.setattr(payments, "fetch_yookassa_payment", not_succeeded)

    _run(bot_module.process_payment_notification(AsyncMock(), "yookassa", {
        "type": "notification", "event": "payment.succeeded",
        "object": {"id": "yk-1", "status": "succeeded",
                   "amount": {"value": "100.00"}, "metadata": {"payment_id": "1"}},
    }))

    assert applied == [], "оплата без подтверждения API не включается"


# ==================== Прочее ====================

def test_legal_route_rejects_traversal():
    import types as _types

    import bot as bot_module

    try:
        _run(bot_module.handle_legal_doc(_types.SimpleNamespace(
            match_info={"doc": "../../app/config.py"}
        )))
    except Exception as exc:
        assert getattr(exc, "status", None) == 404 or "NotFound" in type(exc).__name__
    else:
        raise AssertionError("выход за пределы каталога должен блокироваться")
