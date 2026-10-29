"""Мини-приложение: подпись initData и HTTP API.

Подпись — единственная защита API: без неё любой мог бы подать объявление от
чужого имени. Поэтому проверяем и валидный случай, и подделку, и просрочку.
"""
import asyncio
import hashlib
import hmac
import json
import pathlib
import time
from urllib.parse import quote

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from unittest.mock import AsyncMock

import handlers.miniapp_api as miniapp_api
from config import BOT_TOKEN
from utils import miniapp

USER_ID = 777777


# ==================== Вспомогательное ====================

def make_init_data(
    user_id: int = USER_ID,
    *,
    bot_token: str = None,
    auth_date: int = None,
    query_id: str = "q-1",
    extra: dict = None,
) -> str:
    """Собирает подписанную строку так, как её присылает MAX."""
    token = bot_token if bot_token is not None else BOT_TOKEN
    fields = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "user": json.dumps({"id": user_id, "first_name": "Тест", "language_code": "ru"}),
        "query_id": query_id,
    }
    fields.update(extra or {})
    launch = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    signature = hmac.new(secret, launch.encode(), hashlib.sha256).hexdigest()
    body = "&".join(f"{key}={quote(fields[key], safe='')}" for key in sorted(fields))
    return f"{body}&hash={signature}"


def _routes(app: web.Application) -> None:
    app.router.add_get("/app", miniapp_api.handle_index)
    app.router.add_get("/app/{file}", miniapp_api.handle_static)
    app.router.add_get("/api/miniapp/build", miniapp_api.handle_build)
    app.router.add_get("/api/miniapp/dicts", miniapp_api.handle_dicts)
    app.router.add_get("/api/miniapp/catalog", miniapp_api.handle_catalog)
    app.router.add_get("/api/miniapp/my", miniapp_api.handle_my)
    app.router.add_get("/api/miniapp/listing/{id}", miniapp_api.handle_listing_detail)
    app.router.add_post("/api/miniapp/submit", miniapp_api.handle_submit)
    app.router.add_post("/api/miniapp/update", miniapp_api.handle_update)
    app.router.add_post("/api/miniapp/delete", miniapp_api.handle_delete)
    app.router.add_post("/api/miniapp/promote", miniapp_api.handle_promote)
    app.router.add_post("/api/miniapp/payments/sync", miniapp_api.handle_payments_sync)
    app.router.add_post("/api/miniapp/consent", miniapp_api.handle_consent)
    app.router.add_post("/api/miniapp/repeat", miniapp_api.handle_repeat)


def request(method: str, path: str, *, headers=None, json_body=None, setup=None):
    """Один запрос к тестовому серверу (сервер поднимается на время запроса)."""

    async def runner():
        app = web.Application()
        app["max_api"] = None
        if setup:
            setup(app)
        _routes(app)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            kwargs = {"headers": headers or {}}
            if json_body is not None:
                kwargs["json"] = json_body
            response = await client.request(method, path, **kwargs)
            text = await response.text()
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = {"raw": text}
            return response.status, data
        finally:
            await client.close()

    return asyncio.run(runner())


@pytest.fixture(autouse=True)
def _reset_queries():
    miniapp.reset_attempts()
    yield
    miniapp.reset_attempts()


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    """API не должно ходить в базу в тестах: подменяем модели безопасными заглушками."""
    monkeypatch.setattr(miniapp_api, "_remember_user", lambda user_id: None)
    monkeypatch.setattr(miniapp_api, "is_user_blocked", lambda uid: False)
    monkeypatch.setattr(miniapp_api, "can_create_listing", lambda uid: True)
    monkeypatch.setattr(miniapp_api, "has_full_consent", lambda uid, version: True)
    monkeypatch.setattr(miniapp_api, "get_active_channels", lambda: [
        {"channel_id": -100, "title": "Тестовый городок", "city": "Геленджик",
         "is_active": True, "is_paused": False},
    ])
    monkeypatch.setattr(miniapp_api, "get_category", lambda cid: {"category_id": cid})
    monkeypatch.setattr(
        miniapp_api, "get_category_path", lambda cid: [{"category_id": cid, "name": "Раздел"}]
    )
    monkeypatch.setattr(miniapp_api, "create_listing", lambda **kwargs: 555)
    monkeypatch.setattr(miniapp_api, "attach_listing_to_channel", lambda lid, cid: None)
    monkeypatch.setattr(miniapp_api, "add_listing_photo", lambda lid, payload, order: None)
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": USER_ID, "title": "Велосипед",
        "price": 1500, "description": "Почти новый", "contact_info": "+7 900 000-00-00",
        "category_id": 11, "status": "active", "contact_shared": False,
        "is_promoted": False,
    })
    monkeypatch.setattr(miniapp_api, "get_listing_channel_ids", lambda lid: [-100])
    monkeypatch.setattr(miniapp_api, "get_listing_photos", lambda lid: [])
    monkeypatch.setattr(miniapp_api, "get_seller_listings", lambda uid: [])
    monkeypatch.setattr(miniapp_api, "get_listing_cities", lambda ids: {})
    monkeypatch.setattr(miniapp_api, "get_listing_channels", lambda ids: {})
    monkeypatch.setattr(miniapp_api, "get_pins_for_listings", lambda ids: {})
    monkeypatch.setattr(miniapp_api, "get_listing_post_targets", lambda lid: [
        {"channel_id": -100, "message_id": "m-1"},
    ])
    monkeypatch.setattr(miniapp_api, "update_listing_field", lambda *a, **k: None)
    monkeypatch.setattr(miniapp_api, "replace_listing_photos", lambda lid, payloads: None)
    monkeypatch.setattr(miniapp_api, "send_listing_to_moderation", lambda lid: None)
    monkeypatch.setattr(miniapp_api, "delete_listing", lambda lid: None)
    monkeypatch.setattr(miniapp_api, "log_action", lambda *a, **k: None)
    yield


# ==================== Подпись ====================

def test_valid_signature_is_accepted():
    info = miniapp.validate_init_data(make_init_data(), BOT_TOKEN)

    assert info["user_id"] == USER_ID
    assert info["query_id"] == "q-1"


def test_signature_with_other_token_is_rejected():
    with pytest.raises(miniapp.MiniAppAuthError):
        miniapp.validate_init_data(make_init_data(), "другой-токен")


def test_tampered_user_id_is_rejected():
    """Подмена user_id ломает подпись — это и есть защита."""
    init_data = make_init_data(user_id=USER_ID).replace(
        quote(json.dumps({"id": USER_ID, "first_name": "Тест", "language_code": "ru"}), safe=""),
        quote(json.dumps({"id": 1, "first_name": "Тест", "language_code": "ru"}), safe=""),
    )

    with pytest.raises(miniapp.MiniAppAuthError):
        miniapp.validate_init_data(init_data, BOT_TOKEN)


def test_expired_signature_is_rejected():
    old = make_init_data(auth_date=int(time.time()) - miniapp.INIT_DATA_MAX_AGE - 60)

    with pytest.raises(miniapp.MiniAppAuthError):
        miniapp.validate_init_data(old, BOT_TOKEN)


def test_signature_without_hash_is_rejected():
    with pytest.raises(miniapp.MiniAppAuthError):
        miniapp.validate_init_data("auth_date=1&user=%7B%7D", BOT_TOKEN)


def test_empty_init_data_is_rejected():
    with pytest.raises(miniapp.MiniAppAuthError):
        miniapp.validate_init_data("", BOT_TOKEN)


def test_attempt_is_claimed_once():
    """Одна попытка — одна запись; повтор отдаёт созданное объявление."""
    key = "attempt:1:test"

    assert miniapp.claim_attempt(key) == (True, None)
    assert miniapp.claim_attempt(key) == (False, None), "попытка уже в работе"

    miniapp.remember_attempt(key, 42)
    assert miniapp.claim_attempt(key) == (False, 42), "повтор знает своё объявление"

    miniapp.release_attempt(key)
    assert miniapp.claim_attempt(key) == (True, None), "после снятия метки можно снова"


# ==================== API ====================

def test_api_requires_signature():
    status, data = request("POST", "/api/miniapp/submit", json_body={})

    assert status == 401
    assert data["error"] == "unauthorized"


def test_dicts_returns_cities_and_limits(monkeypatch):
    monkeypatch.setattr(miniapp_api, "get_active_channels", lambda: [
        {"channel_id": -100, "title": "Тестовый городок", "city": "Геленджик",
         "is_active": True, "is_paused": False},
    ])
    monkeypatch.setattr(miniapp_api, "get_root_categories", lambda: [
        {"category_id": 1, "name": "Транспорт"},
    ])
    monkeypatch.setattr(miniapp_api, "get_subcategories", lambda parent: [])

    status, data = request(
        "GET", "/api/miniapp/dicts", headers={"X-Init-Data": make_init_data()}
    )

    assert status == 200
    assert data["cities"][0]["city"] == "Геленджик"
    assert data["categories"][0]["name"] == "Транспорт"
    assert data["limits"]["photos"] == 5


def test_submit_requires_consent(monkeypatch):
    monkeypatch.setattr(miniapp_api, "has_full_consent", lambda uid, version: False)

    status, data = request(
        "POST", "/api/miniapp/submit",
        headers={"X-Init-Data": make_init_data(query_id="q-consent")},
        json_body={"cities": [-100], "category_id": 1, "title": "Велосипед"},
    )

    assert status == 403
    assert data["error"] == "consent_required"


def test_submit_creates_listing(monkeypatch):
    created = {}

    def fake_create(**kwargs):
        created.update(kwargs)
        return 555

    monkeypatch.setattr(miniapp_api, "has_full_consent", lambda uid, version: True)
    monkeypatch.setattr(miniapp_api, "is_user_blocked", lambda uid: False)
    monkeypatch.setattr(miniapp_api, "can_create_listing", lambda uid: True)
    monkeypatch.setattr(miniapp_api, "get_active_channels", lambda: [
        {"channel_id": -100, "title": "Тестовый городок", "city": "Геленджик",
         "is_active": True, "is_paused": False},
    ])
    monkeypatch.setattr(miniapp_api, "get_category", lambda cid: {"category_id": 1})
    monkeypatch.setattr(miniapp_api, "create_listing", fake_create)
    attached = []
    monkeypatch.setattr(miniapp_api, "attach_listing_to_channel",
                        lambda lid, cid: attached.append((lid, cid)))
    photos = []
    monkeypatch.setattr(miniapp_api, "add_listing_photo",
                        lambda lid, payload, order: photos.append((lid, order)))

    status, data = request(
        "POST", "/api/miniapp/submit",
        headers={"X-Init-Data": make_init_data(query_id="q-create")},
        json_body={
            "cities": [-100],
            "category_id": 1,
            "title": "Велосипед в хорошем состоянии",
            "price": "1500",
            "description": "Почти новый",
            "contact": "+7 900 000-00-00",
            "photos": [{"token": "photo-token"}],
        },
    )

    assert status == 200, data
    assert data["listing_id"] == 555
    assert created["title"] == "Велосипед в хорошем состоянии"
    assert created["price"] == 1500.0
    assert attached == [(555, -100)]
    assert photos == [(555, 0)]


def test_submit_rejects_bad_title(monkeypatch):
    monkeypatch.setattr(miniapp_api, "has_full_consent", lambda uid, version: True)
    monkeypatch.setattr(miniapp_api, "is_user_blocked", lambda uid: False)
    monkeypatch.setattr(miniapp_api, "can_create_listing", lambda uid: True)

    status, data = request(
        "POST", "/api/miniapp/submit",
        headers={"X-Init-Data": make_init_data(query_id="q-bad")},
        json_body={"cities": [-100], "category_id": 1, "title": "ок"},
    )

    assert status == 400
    assert "Название" in data["message"]


def test_duplicate_attempt_returns_same_listing(monkeypatch):
    """Двойной тап и повтор после таймаута не создают второе объявление."""
    calls = []

    def fake_create(**kwargs):
        calls.append(kwargs["title"])
        return 555

    monkeypatch.setattr(miniapp_api, "create_listing", fake_create)
    headers = {"X-Init-Data": make_init_data(query_id="q-att")}
    body = {
        "cities": [-100], "category_id": 1, "title": "Велосипед",
        "attempt_id": "6f1c3a2e-1bcd-4f00-9a11-2c3d4e5f6a7b",
        "contact": "+7 900 000-00-00",
    }

    first, data1 = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)
    second, data2 = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert first == 200, data1
    assert data1["listing_id"] == 555
    assert second == 200, data2
    assert data2["duplicate"] is True, "повтор отдаёт то же объявление, а не ошибку"
    assert data2["listing_id"] == 555
    assert calls == ["Велосипед"], "объявление создано один раз"


def test_validation_error_does_not_burn_attempt(monkeypatch):
    """Отказ по форме не занимает попытку: исправленную форму можно отправить."""
    created = []
    monkeypatch.setattr(miniapp_api, "create_listing",
                        lambda **kwargs: created.append(kwargs["title"]) or 555)
    headers = {"X-Init-Data": make_init_data(query_id="q-fix")}
    body = {"cities": [-100], "category_id": 1, "title": "ок", "attempt_id": "fix-1",
            "contact": "+7 900 000-00-00"}

    bad, data = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert bad == 400
    assert "Название" in data["message"]

    body["title"] = "Велосипед в хорошем состоянии"
    ok, data = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert ok == 200, data
    assert created == ["Велосипед в хорошем состоянии"]


def test_new_attempt_creates_second_listing(monkeypatch):
    """Следующее нажатие — новая попытка: человек может подать ещё объявление."""
    created = []

    def fake_create(**kwargs):
        created.append(kwargs["title"])
        return 500 + len(created)

    monkeypatch.setattr(miniapp_api, "create_listing", fake_create)
    headers = {"X-Init-Data": make_init_data(query_id="q-many")}
    body = {"cities": [-100], "category_id": 1, "title": "Велосипед",
            "attempt_id": "one", "contact": "+7 900 000-00-00"}

    request("POST", "/api/miniapp/submit", headers=headers, json_body=body)
    body["attempt_id"] = "two"
    status, data = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert status == 200, data
    assert data["listing_id"] == 502
    assert created == ["Велосипед", "Велосипед"]


def test_failed_creation_releases_attempt(monkeypatch):
    """Не удалось сохранить — метку снимаем, иначе повтор упирался бы в «в работе»."""
    results = [None, 777]

    def fake_create(**kwargs):
        return results.pop(0)

    monkeypatch.setattr(miniapp_api, "create_listing", fake_create)
    headers = {"X-Init-Data": make_init_data(query_id="q-retry")}
    body = {"cities": [-100], "category_id": 1, "title": "Велосипед",
            "attempt_id": "retry-1", "contact": "+7 900 000-00-00"}

    first, _data = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)
    second, data = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert first == 500
    assert second == 200, data
    assert data["listing_id"] == 777


def test_old_client_duplicate_detected_by_content(monkeypatch):
    """Без `attempt_id`: тот же текст склеивается, исправленный — новая попытка."""
    created = []
    monkeypatch.setattr(miniapp_api, "create_listing",
                        lambda **kwargs: created.append(kwargs["title"]) or 555)
    headers = {"X-Init-Data": make_init_data(query_id="q-old")}
    body = {"cities": [-100], "category_id": 1, "title": "Велосипед",
            "contact": "+7 900 000-00-00"}

    request("POST", "/api/miniapp/submit", headers=headers, json_body=body)
    second, data = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert second == 200
    assert data["duplicate"] is True

    body["title"] = "Другой велосипед"
    third, data3 = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert third == 200, data3
    assert "duplicate" not in data3
    assert created == ["Велосипед", "Другой велосипед"]


def test_in_flight_attempt_reports_pending(monkeypatch):
    """Пока первая отправка в работе, вторая просит подождать, а не создаёт дубль."""
    monkeypatch.setattr(miniapp_api, "create_listing", lambda **kwargs: 555)
    body = {"cities": [-100], "category_id": 1, "title": "Велосипед",
            "attempt_id": "busy-1", "contact": "+7 900 000-00-00"}
    miniapp.claim_attempt(
        miniapp_api._attempt_key({"user_id": USER_ID, "query_id": "q-busy"}, body)
    )

    status, data = request(
        "POST", "/api/miniapp/submit",
        headers={"X-Init-Data": make_init_data(query_id="q-busy")},
        json_body=body,
    )

    assert status == 409
    assert data["error"] == "pending"


# ==================== Правка и «подать заново» ====================

def test_listing_detail_returns_own_listing():
    status, data = request(
        "GET", "/api/miniapp/listing/42", headers={"X-Init-Data": make_init_data()}
    )

    assert status == 200
    assert data["listing"]["id"] == 42
    assert data["is_owner"] is True, "своё объявление приходит для правки"
    assert data["can_edit"] is True
    assert data["city_ids"] == [-100], "id каналов нужны форме правки"
    assert data["listing"]["category"] == "Раздел"
    assert data["listing"]["status_text"] == "Активно"
    assert data["can_repeat"] is False, "активное объявление заново не подают"


def test_detail_payload_keeps_the_form_contract(monkeypatch):
    """Контракт формы правки: города выбираются числами, названия — только для показа.

    Именно этой связки не хватало. В `3cfd658` карточка получила `city_ids` и
    названия в `cities`, а форма продолжала брать `cities` — город переставал
    сниматься, а сохранение падало на `int('Варениковская')`.
    """
    monkeypatch.setattr(miniapp_api, "get_listing_cities",
                        lambda ids: {42: ["Варениковская"]})

    status, data = request(
        "GET", "/api/miniapp/listing/42", headers={"X-Init-Data": make_init_data()}
    )

    assert status == 200
    assert data["city_ids"] == [-100], "выбор — по id канала"
    assert data["cities"] == ["Варениковская"], "названия — для показа"
    assert len(data["cities"]) == len(data["city_ids"]), "по одному названию на канал"


def test_listing_detail_opens_published_listing_of_another_seller(monkeypatch):
    """Чужое опубликованное объявление в каталоге должно открываться."""
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": 424242, "title": "Чужое", "status": "active",
        "price": 990, "description": "Описание", "category_id": 11,
    })

    status, data = request(
        "GET", "/api/miniapp/listing/42", headers={"X-Init-Data": make_init_data()}
    )

    assert status == 200
    assert data["is_owner"] is False
    assert data["can_edit"] is False, "чужое объявление не редактируем"
    assert data["listing"]["title"] == "Чужое"


def test_listing_detail_hides_unpublished_listing_of_another_seller(monkeypatch):
    """Отклонённое или снятое чужое объявление по номеру не достать."""
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": 424242, "title": "Чужое", "status": "rejected",
    })
    monkeypatch.setattr(miniapp_api, "get_listing_channel_ids", lambda lid: [])

    status, data = request(
        "GET", "/api/miniapp/listing/42", headers={"X-Init-Data": make_init_data()}
    )

    assert status == 404
    assert data["error"] == "not_found"


def test_update_changes_fields_and_resends_for_moderation(monkeypatch):
    updated = []
    monkeypatch.setattr(miniapp_api, "update_listing_field",
                        lambda lid, field, value: updated.append((field, value)))
    hidden = []
    monkeypatch.setattr(
        "handlers.seller._hide_channel_posts",
        lambda api, lid: asyncio.sleep(0, result=hidden.append(lid)),
    )
    monkeypatch.setattr(
        "handlers.seller._notify_moderators_about_edit",
        lambda api, lid, title: asyncio.sleep(0),
    )

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body={
            "listing_id": 42, "category_id": 11, "title": "Велосипед новый",
            "price": "2000", "description": "Обновлённое описание",
            "contact": "+7 900 111-11-11", "photos": [],
        },
    )

    assert status == 200, data
    assert data["remoderated"] is True
    fields = dict(updated)
    assert fields["title"] == "Велосипед новый"
    assert fields["price"] == 2000.0
    assert fields["category_id"] == 11
    assert hidden == [42], "опубликованный пост снимаем до повторной проверки"


# ==================== Правка: города можно менять ====================

def _patch_city_edit(monkeypatch, current, channels, pins=None):
    """Готовит правку городов: и мини-приложение, и общий помощник бота."""
    from handlers import seller

    added, removed, moderated = [], [], []
    monkeypatch.setattr(miniapp_api, "get_listing_channel_ids", lambda lid: list(current))
    monkeypatch.setattr(miniapp_api, "get_active_channels", lambda: channels)
    monkeypatch.setattr(miniapp_api, "get_pins_for_listings", lambda ids: pins or {})
    for module in (miniapp_api, seller):
        monkeypatch.setattr(module, "add_listing_channel",
                            lambda lid, cid: added.append(cid))
        monkeypatch.setattr(module, "remove_listing_channel",
                            lambda lid, cid: removed.append(cid))
        monkeypatch.setattr(module, "send_listing_to_moderation",
                            lambda lid: moderated.append(lid))
    monkeypatch.setattr(miniapp_api, "update_listing_field", lambda *a, **k: None)
    monkeypatch.setattr("handlers.seller.get_listing_post_targets", lambda lid: [
        {"channel_id": -100, "message_id": "m-100"},
        {"channel_id": -200, "message_id": "m-200"},
    ])
    monkeypatch.setattr("handlers.seller._hide_channel_posts",
                        lambda api, lid: asyncio.sleep(0))
    monkeypatch.setattr("handlers.seller._notify_moderators_about_edit",
                        lambda api, lid, title: asyncio.sleep(0))
    monkeypatch.setattr("handlers.seller.notify.notify_channel_staff",
                        lambda api, channel_id, text, *a, **k: asyncio.sleep(0))
    return added, removed, moderated


def _channels(*ids):
    return [
        {"channel_id": cid, "title": f"Канал {cid}", "city": f"Город {cid}",
         "is_active": True, "is_paused": False}
        for cid in ids
    ]


def _update_body(**overrides):
    # Значения совпадают с текущим объявлением из _no_db: так правка «только города»
    # не выглядит как правка текста
    body = {
        "listing_id": 42, "category_id": 11, "title": "Велосипед",
        "price": "1500", "description": "Почти новый",
        "contact": "+7 900 000-00-00",
        "photos": [],
    }
    body.update(overrides)
    return body


def test_delete_releases_the_channel_pin(monkeypatch):
    """Удаляем объявление — шапка канала возвращается на место."""
    released = []

    async def fake_release(api, channel_id, header_mid=""):
        released.append((channel_id, header_mid))
        return True

    monkeypatch.setattr("utils.billing.release_channel_pin", fake_release)
    monkeypatch.setattr(miniapp_api, "get_listing_pins", lambda lid: [
        {"channel_id": -100, "header_mid": "h-1"},
    ])
    monkeypatch.setattr("handlers.seller._hide_channel_posts",
                        lambda api, lid: asyncio.sleep(0))

    status, data = request(
        "POST", "/api/miniapp/delete",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body={"listing_id": 42},
    )

    assert status == 200, data
    assert released == [(-100, "h-1")], "закреп снят, шапка возвращена"


def test_update_adds_a_new_city(monkeypatch):
    """Добавление города не трогает посты в уже одобренных городах."""
    added, removed, moderated = _patch_city_edit(
        monkeypatch, [-100], _channels(-100, -200)
    )
    hidden, notified = [], []

    async def fake_hide(api, lid):
        hidden.append(lid)

    async def fake_notify(api, channel_id, text, *args, **kwargs):
        notified.append(channel_id)

    monkeypatch.setattr("handlers.seller._hide_channel_posts", fake_hide)
    monkeypatch.setattr("handlers.seller.notify.notify_channel_staff", fake_notify)

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body=_update_body(city_ids=[-100, -200]),
    )

    assert status == 200, data
    assert added == [-200], "новый канал добавлен"
    assert removed == []
    assert hidden == [], "прежние посты остаются на месте"
    assert moderated == [], "всё объявление заново не проверяем"
    assert notified == [-200], "модератор нового города узнал о проверке"
    assert data["remoderated"] is True


def test_update_text_takes_posts_down_everywhere(monkeypatch):
    """Правка текста — общая: посты снимаем во всех городах, проверяем заново."""
    added, removed, moderated = _patch_city_edit(
        monkeypatch, [-100], _channels(-100, -200)
    )
    hidden = []

    async def fake_hide(api, lid):
        hidden.append(lid)

    monkeypatch.setattr("handlers.seller._hide_channel_posts", fake_hide)

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body=_update_body(title="Велосипед новый", city_ids=[-100, -200]),
    )

    assert status == 200, data
    assert hidden == [42], "посты снимаем: текст изменился"
    assert moderated == [42]
    assert added == [-200]


def test_update_with_city_names_returns_400_not_500(monkeypatch):
    """Регрессия: приложение присылало названия городов — сервер падал с 500."""
    _patch_city_edit(monkeypatch, [-100], _channels(-100, -200))

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body=_update_body(city_ids=["Варениковская"]),
    )

    assert status == 400, data
    assert data["error"] == "bad_city"


def test_edit_sends_city_ids_not_names():
    """Форма правки берёт идентификаторы каналов, а не названия городов.

    Поведение проверяют клиентские тесты (`tests/js`), здесь — дешёвая страховка на
    уровне исходника: сборка городов живёт в `citiesForEdit` и читает `city_ids`.
    """
    root = pathlib.Path(__file__).resolve().parent.parent
    script = (root / "miniapp" / "app.js").read_text(encoding="utf-8")

    assert "function citiesForEdit(data)" in script
    assert "(data.city_ids || [])" in script
    assert "(data.cities || [])" not in script


def test_update_removes_a_city(monkeypatch):
    """Снятый город теряет пост, объявление остаётся в остальных."""
    added, removed, moderated = _patch_city_edit(
        monkeypatch, [-100, -200], _channels(-100, -200)
    )
    deleted = []

    async def fake_delete(mid):
        deleted.append(mid)
        return True

    api = AsyncMock()
    api.delete_message = fake_delete

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": api}),
        json_body=_update_body(city_ids=[-100]),
    )

    assert status == 200, data
    assert removed == [-200]
    assert added == []
    assert deleted == ["m-200"], "пост снятого города удалён"
    assert moderated == [], "остальные города не трогаем"


def test_update_keeps_at_least_one_city(monkeypatch):
    _patch_city_edit(monkeypatch, [-100], _channels(-100))

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body=_update_body(city_ids=[]),
    )

    assert status == 400
    assert "хотя бы один город" in data["message"]


def test_update_refuses_paused_city(monkeypatch):
    channels = _channels(-100, -200)
    channels[1]["is_paused"] = True
    _patch_city_edit(monkeypatch, [-100], channels)

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body=_update_body(city_ids=[-100, -200]),
    )

    assert status == 409
    assert data["error"] == "city_paused"


def test_update_frees_the_pin_when_city_is_removed(monkeypatch):
    """Нельзя держать шапку канала занятой: снятому городу возвращаем шапку."""
    _patch_city_edit(
        monkeypatch, [-100, -200], _channels(-100, -200),
        pins={42: {"channel_id": -200, "until": None}},
    )
    released = []

    async def fake_release(api, channel_id, header_mid=""):
        released.append(channel_id)
        return True

    monkeypatch.setattr("utils.billing.release_channel_pin", fake_release)

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body=_update_body(city_ids=[-100]),
    )

    assert status == 200, data
    assert released == [-200], "закреп снятого города освобождён"
    assert data["remoderated"] is True


def test_update_keeps_existing_city_choice(monkeypatch):
    """Оставить только новые города нельзя: должно остаться место публикации."""
    _patch_city_edit(monkeypatch, [-100], _channels(-100, -200))

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body=_update_body(city_ids=[-200]),
    )

    assert status == 400
    assert "уже опубликовано" in data["message"]


def test_update_rejects_bad_price(monkeypatch):
    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        json_body={
            "listing_id": 42, "category_id": 11, "title": "Велосипед",
            "price": "дорого", "contact": "+7 900 000-00-00",
        },
    )

    assert status == 400
    assert "Цена" in data["message"]


def test_repeat_copies_sold_listing(monkeypatch):
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": USER_ID, "title": "Велосипед",
        "price": 1500, "description": "Почти новый", "contact_info": "+7 900 000-00-00",
        "category_id": 11, "status": "sold", "contact_shared": False,
    })
    monkeypatch.setattr(miniapp_api, "get_listing_photos",
                        lambda lid: [{"token": "photo-1"}])
    created = {}
    monkeypatch.setattr(miniapp_api, "create_listing",
                        lambda **kwargs: created.update(kwargs) or 777)
    attached = []
    monkeypatch.setattr(miniapp_api, "attach_listing_to_channel",
                        lambda lid, cid: attached.append((lid, cid)))
    photos = []
    monkeypatch.setattr(miniapp_api, "add_listing_photo",
                        lambda lid, payload, order: photos.append((lid, order)))

    status, data = request(
        "POST", "/api/miniapp/repeat",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42},
    )

    assert status == 200, data
    assert data["listing_id"] == 777
    assert created["title"] == "Велосипед"
    assert created["price"] == 1500
    assert attached == [(777, -100)]
    assert photos == [(777, 0)]


def test_repeat_rejects_active_listing(monkeypatch):
    status, data = request(
        "POST", "/api/miniapp/repeat",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42},
    )

    assert status == 409
    assert data["error"] == "status"


# ==================== Каталог по разделам ====================

def test_catalog_category_includes_subcategories(monkeypatch):
    """Выбрали «Одежда» — видно и «Женское», и «Детское»: фильтр по всему разделу."""
    monkeypatch.setattr("models.get_category_descendants", lambda cid: [cid, 21, 22])
    called = {}

    def fake_across(category_id=None, words=None, exclude=None, limit=10, offset=0,
                    category_ids=None):
        called["category_id"] = category_id
        called["category_ids"] = category_ids
        return [{"listing_id": 7, "title": "Пальто", "price": 7400}]

    monkeypatch.setattr("models.search_listings_across_channels", fake_across)

    status, data = request(
        "GET", "/api/miniapp/catalog?category=2",
        headers={"X-Init-Data": make_init_data()},
    )

    assert status == 200, data
    assert called["category_ids"] == [2, 21, 22], "раздел целиком, а не только узел"
    assert called["category_id"] is None
    assert [item["id"] for item in data["items"]] == [7]


# ==================== Страница ====================

def test_index_page_is_served():
    status, data = request("GET", "/app")

    assert status == 200
    assert "Барахолка" in data["raw"]


def test_build_endpoint_reports_frontend_build():
    """По этой метке видно, какая версия страницы реально работает на сервере."""
    status, data = request("GET", "/api/miniapp/build")

    assert status == 200
    assert data["build"] == miniapp_api.BUILD
    assert data["app_version"]


def test_static_file_works_with_version_query():
    """Ссылки в странице идут с ?v=... — маршрут должен их отдавать."""
    status, data = request("GET", "/app/app.css?v=2026-10-27-m3")

    assert status == 200
    assert "--md-primary" in data["raw"], "должен отдаваться CSS Material 3"


def test_unknown_static_file_is_not_served():
    status, _data = request("GET", "/app/../bot.py")

    assert status in (404, 400)


def test_catalog_nav_helps_walk_categories():
    """Разделы каталога: выбранный остаётся видимым, подразделы рядом, есть «Назад».

    Проверяем разметку и скрипт, потому что поведение живёт в браузере: так регрессия
    (например, случайно удалённая подсказка или кнопка возврата) видна сразу в тестах.
    """
    html_status, html = request("GET", "/app")
    css_status, css = request("GET", "/app/app.css")

    assert html_status == 200
    assert 'id="catalogHint"' in html["raw"], "подсказка под разделами"
    assert css_status == 200
    assert ".chip--back" in css["raw"], "стиль кнопки «Назад»"

    root = pathlib.Path(__file__).resolve().parent.parent
    script = (root / "miniapp" / "app.js").read_text(encoding="utf-8")
    assert "function setCatalogPath" in script
    assert "setCatalogPath(path.slice(0, -1))" in script, "снятие выбора поднимает на уровень выше"
    assert "chip--back" in script
    assert "← Назад" in script


def test_my_listings_get_fresh_photos(monkeypatch):
    """«Мои» показывает фото так же, как каталог: ссылку берём у MAX, не из базы."""
    monkeypatch.setattr(miniapp_api, "get_seller_listings", lambda uid: [
        {"listing_id": 21, "title": "Плед", "price": 2400, "status": "active"},
    ])

    async def fake_urls(api, listing_ids):
        return {21: ["https://i.oneme.ru/i?r=mine"]}

    monkeypatch.setattr(miniapp_api, "_fresh_photo_urls", fake_urls)

    status, data = request("GET", "/api/miniapp/my", headers={"X-Init-Data": make_init_data()})

    assert status == 200
    assert data["items"][0]["photo"] == "https://i.oneme.ru/i?r=mine"


def test_header_does_not_list_cities():
    """В шапке нет перечисления городов: приложение не ограничено тремя городами."""
    status, data = request("GET", "/app")

    assert status == 200
    assert "Городские объявления" in data["raw"]
    for city in ("Новороссийск", "Анапа", "Геленджик"):
        assert city not in data["raw"], f"{city} не должен быть зашит в шапку"


# ==================== Цена, фото, пауза, метка сборки ====================

def test_submit_accepts_empty_price_as_free(monkeypatch):
    """Подсказка «оставьте пустым — бесплатно» должна работать, а не отказывать."""
    created = {}
    monkeypatch.setattr(miniapp_api, "create_listing",
                        lambda **kwargs: created.update(kwargs) or 555)

    status, data = request(
        "POST", "/api/miniapp/submit",
        headers={"X-Init-Data": make_init_data(query_id="q-free")},
        json_body={
            "cities": [-100], "category_id": 1, "title": "Плед отдам даром",
            "price": "", "description": "Забирайте", "contact": "+7 900 000-00-00",
        },
    )

    assert status == 200, data
    assert created["price"] == 0.0


def test_submit_accepts_missing_price_as_free(monkeypatch):
    created = {}
    monkeypatch.setattr(miniapp_api, "create_listing",
                        lambda **kwargs: created.update(kwargs) or 555)

    status, data = request(
        "POST", "/api/miniapp/submit",
        headers={"X-Init-Data": make_init_data(query_id="q-free-2")},
        json_body={
            "cities": [-100], "category_id": 1, "title": "Плед отдам даром",
            "contact": "+7 900 000-00-00",
        },
    )

    assert status == 200, data
    assert created["price"] == 0.0


def test_update_accepts_empty_price_as_free(monkeypatch):
    updated = {}
    monkeypatch.setattr(
        miniapp_api, "update_listing_field",
        lambda lid, field, value: updated.__setitem__(field, value),
    )

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": None}),
        json_body={
            "listing_id": 42, "category_id": 11, "title": "Велосипед",
            "price": "", "contact": "+7 900 111-11-11", "photos": [],
        },
    )

    assert status == 200, data
    assert updated["price"] == 0.0


def test_update_keeps_photo_without_token(monkeypatch):
    """В базе бывает `{"url": ...}` и строка-токен: правка не должна их терять."""
    saved = {}
    monkeypatch.setattr(miniapp_api, "replace_listing_photos",
                        lambda lid, payloads: saved.update(payloads=payloads))
    monkeypatch.setattr(miniapp_api, "get_listing_photos", lambda lid: [
        {"url": "https://i.oneme.ru/i?r=a"}, "tok-b",
    ])

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": None}),
        json_body={
            "listing_id": 42, "category_id": 11, "title": "Велосипед",
            "price": "2000", "contact": "+7 900 111-11-11",
            "photos": [{"url": "https://i.oneme.ru/i?r=a"}, "tok-b"],
        },
    )

    assert status == 200, data
    assert saved["payloads"] == [{"url": "https://i.oneme.ru/i?r=a"}, {"token": "tok-b"}]


def test_update_writes_nothing_when_photos_rejected(monkeypatch):
    """Отказ по числу фото не должен оставлять объявление с подменёнными полями."""
    written = []
    monkeypatch.setattr(miniapp_api, "update_listing_field",
                        lambda lid, field, value: written.append(field))

    status, data = request(
        "POST", "/api/miniapp/update",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": None}),
        json_body={
            "listing_id": 42, "category_id": 11, "title": "Велосипед",
            "price": "2000", "contact": "+7 900 111-11-11",
            "photos": [{"token": f"t{i}"} for i in range(6)],
        },
    )

    assert status == 400
    assert "Фото" in data["message"]
    assert written == []


def test_dicts_expose_paused_city_for_catalog(monkeypatch):
    """Город на паузе: в форме подачи его нет, в фильтре каталога — есть."""
    monkeypatch.setattr(miniapp_api, "get_active_channels", lambda: [
        {"channel_id": -100, "title": "Городок", "city": "Геленджик",
         "is_active": True, "is_paused": True},
    ])
    monkeypatch.setattr(miniapp_api, "get_root_categories", lambda: [])
    monkeypatch.setattr(miniapp_api, "get_subcategories", lambda parent: [])

    status, data = request("GET", "/api/miniapp/dicts",
                           headers={"X-Init-Data": make_init_data()})

    assert status == 200
    assert data["cities"][0]["accepts"] is False, "в форме город не предлагаем"
    assert data["catalog_cities"] == ["Геленджик"], "в каталоге он остаётся"


def test_catalog_searches_paused_city(monkeypatch):
    """Пауза останавливает приём, а не показ: объявления города обязаны находиться."""
    monkeypatch.setattr(miniapp_api, "get_active_channels", lambda: [
        {"channel_id": -100, "title": "Городок", "city": "Геленджик",
         "is_active": True, "is_paused": True},
    ])
    called = []

    def fake_search(channel_id, category_id=None, words=None, exclude=None,
                    limit=50, category_ids=None):
        called.append(channel_id)
        return [{"listing_id": 5, "title": "Плед", "price": 500}]

    monkeypatch.setattr("models.search_listings_in_channel", fake_search)

    status, data = request(
        "GET", "/api/miniapp/catalog?city=" + quote("Геленджик"),
        headers={"X-Init-Data": make_init_data()},
    )

    assert status == 200, data
    assert called == [-100]
    assert [item["id"] for item in data["items"]] == [5]


def test_catalog_unknown_city_returns_empty(monkeypatch):
    """Города нет — пусто, а не весь каталог: иначе фильтр молча не фильтрует."""
    called = []
    monkeypatch.setattr("models.search_listings_across_channels",
                        lambda *a, **k: called.append(1) or [])

    status, data = request(
        "GET", "/api/miniapp/catalog?city=" + quote("Атлантида"),
        headers={"X-Init-Data": make_init_data()},
    )

    assert status == 200, data
    assert data["items"] == []
    assert called == []


def test_index_page_uses_single_build_marker():
    """Страница и /api/miniapp/build не могут разойтись: номер подставляет сервер."""
    status, data = request("GET", "/app")

    assert status == 200
    assert "__BUILD__" not in data["raw"], "плейсхолдер должен быть заменён"
    assert data["raw"].count(f"?v={miniapp_api.BUILD}") == 2, "CSS и JS — одной сборки"


def test_consent_is_the_first_screen():
    """Без согласия приложение не пускает дальше первого экрана — как бот.

    Согласие общее с ботом: оба пишут одни и те же поля и сверяются с
    LEGAL_VERSION, поэтому достаточно подтвердить один раз в любом месте.
    """
    status, data = request("GET", "/app")
    html = data["raw"]

    assert status == 200
    assert 'id="view-consent"' in html, "отдельный экран согласия"
    # Ссылка настоящая (работает даже без JS), а клик перехватывается, чтобы
    # открыть документы в системном браузере через WebApp.openLink
    assert 'href="/legal"' in html, "ссылка на документы ведёт на страницу со списком"
    assert "data-external" in html

    root = pathlib.Path(__file__).resolve().parent.parent
    script = (root / "miniapp" / "app.js").read_text(encoding="utf-8")
    assert 'if (!state.consent)' in script, "дальше первого экрана не идём"
    assert '$("tabbar").hidden' in script, "вкладки прячем до согласия"
    assert 'state.view === "consent"' in script
    assert "bridge.openLink" in script, "документы открываются в системном браузере"
    assert "absoluteUrl" in script, "бриджу нужен абсолютный адрес"
    assert "visibilitychange" in script, "если бридж не сработал — переходим сами"


# ==================== Удаление объявления и телефон в карточке ====================

def test_delete_own_listing(monkeypatch):
    """Удаление: снимаем посты и помечаем объявление удалённым."""
    import handlers.seller as seller

    deleted = []
    hidden = []
    monkeypatch.setattr(miniapp_api, "delete_listing", lambda lid: deleted.append(lid))
    monkeypatch.setattr(
        seller, "_hide_channel_posts",
        lambda api, lid: asyncio.sleep(0, result=hidden.append(lid)),
    )

    status, data = request(
        "POST", "/api/miniapp/delete",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body={"listing_id": 42},
    )

    assert status == 200, data
    assert data["ok"] is True
    assert hidden == [42], "пост в канале снимается до смены статуса"
    assert deleted == [42]


def test_delete_rejects_foreign_listing(monkeypatch):
    """Чужое объявление по номеру не удалить."""
    deleted = []
    monkeypatch.setattr(miniapp_api, "delete_listing", lambda lid: deleted.append(lid))
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": 424242, "title": "Чужое", "status": "active",
    })

    status, data = request(
        "POST", "/api/miniapp/delete",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42},
    )

    assert status == 404
    assert data["error"] == "not_found"
    assert deleted == []


def test_delete_of_deleted_listing_is_idempotent(monkeypatch):
    deleted = []
    monkeypatch.setattr(miniapp_api, "delete_listing", lambda lid: deleted.append(lid))
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": USER_ID, "title": "Своё", "status": "deleted",
    })

    status, data = request(
        "POST", "/api/miniapp/delete",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42},
    )

    assert status == 200
    assert data["already"] is True
    assert deleted == [], "повторно ничего не меняем"


def test_listing_detail_has_phone_link():
    """Телефон из контакта приходит готовой tel:-ссылкой, как в посте канала."""
    status, data = request("GET", "/api/miniapp/listing/42",
                           headers={"X-Init-Data": make_init_data()})

    assert status == 200
    assert data["listing"]["phone_tel"] == "tel:+79000000000"


def test_listing_card_has_a_second_back_button():
    """Внизу длинной карточки — дубль «Назад»: верхняя кнопка уезжает из вида."""
    status, data = request("GET", "/app")
    html = data["raw"]

    assert status == 200
    assert 'id="detailBackBottom"' in html
    assert html.count("← Назад") == 2, "одна кнопка сверху, одна внизу"

    root = pathlib.Path(__file__).resolve().parent.parent
    script = (root / "miniapp" / "app.js").read_text(encoding="utf-8")
    assert '$("detailBackBottom").addEventListener' in script


# ==================== Резервное хранилище ключей попыток ====================
#
# Redis на Amvera чаще всего недоступен, поэтому ключи попыток должны жить в базе:
# словарь в памяти не переживает перезапуск контейнера, и дубль объявления
# становился возможным ровно после деплоя.

def test_attempts_use_database_when_redis_is_down(monkeypatch):
    import models

    monkeypatch.setattr(miniapp, "_use_fallback", True)
    calls = []
    monkeypatch.setattr(
        models, "claim_attempt_key",
        lambda key, ttl: calls.append(("claim", key)) or (True, None),
    )
    monkeypatch.setattr(
        models, "remember_attempt_key",
        lambda key, listing_id, ttl: calls.append(("remember", listing_id)),
    )
    monkeypatch.setattr(
        models, "release_attempt_key",
        lambda key: calls.append(("release", key)),
    )

    assert miniapp.claim_attempt("k1") == (True, None)
    miniapp.remember_attempt("k1", 42)
    miniapp.release_attempt("k1")

    assert calls == [("claim", "k1"), ("remember", 42), ("release", "k1")]


def test_attempts_fall_back_to_memory_when_database_fails(monkeypatch):
    """И база недоступна — работаем, но предупреждаем в лог."""
    import models

    monkeypatch.setattr(miniapp, "_use_fallback", True)

    def boom(*args, **kwargs):
        raise RuntimeError("база недоступна")

    monkeypatch.setattr(models, "claim_attempt_key", boom)
    monkeypatch.setattr(models, "remember_attempt_key", boom)
    monkeypatch.setattr(models, "release_attempt_key", boom)

    assert miniapp.claim_attempt("mem-1") == (True, None)
    miniapp.remember_attempt("mem-1", 7)
    assert miniapp.claim_attempt("mem-1") == (False, 7)
    miniapp.release_attempt("mem-1")
    assert miniapp.claim_attempt("mem-1") == (True, None)


def test_startup_check_switches_to_database(monkeypatch):
    """Проверка при старте: Redis не ответил — до перезапуска работаем с базой."""
    from utils import redis_guard

    class Broken:
        def ping(self):
            raise OSError("нет связи")

    monkeypatch.setattr(miniapp, "get_client", lambda: Broken())
    monkeypatch.setattr(redis_guard, "enabled", lambda: True)
    monkeypatch.setattr(miniapp, "_use_fallback", False)
    redis_guard.reset()

    status = miniapp.storage_status()

    assert "база данных" in status
    assert miniapp._use_fallback is True, "Redis больше не дёргаем до перезапуска"
    assert redis_guard.ready() is False


def test_submit_works_when_redis_is_down(monkeypatch):
    """Полный путь: Redis недоступен, ключи в базе, дубль не создаётся."""
    import models

    monkeypatch.setattr(miniapp, "_use_fallback", True)
    stored = {}

    def claim(key, ttl):
        if key in stored:
            return False, stored[key]
        stored[key] = None
        return True, None

    monkeypatch.setattr(models, "claim_attempt_key", claim)
    monkeypatch.setattr(
        models, "remember_attempt_key", lambda key, lid, ttl: stored.update({key: lid})
    )
    monkeypatch.setattr(models, "release_attempt_key", lambda key: stored.pop(key, None))

    created = []
    monkeypatch.setattr(miniapp_api, "create_listing",
                        lambda **kwargs: created.append(kwargs["title"]) or 555)
    headers = {"X-Init-Data": make_init_data(query_id="q-db")}
    body = {"cities": [-100], "category_id": 1, "title": "Велосипед",
            "contact": "+7 900 000-00-00", "attempt_id": "db-1"}

    first, data1 = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)
    second, data2 = request("POST", "/api/miniapp/submit", headers=headers, json_body=body)

    assert first == 200, data1
    assert data1["listing_id"] == 555
    assert second == 200, data2
    assert data2["duplicate"] is True
    assert data2["listing_id"] == 555
    assert created == ["Велосипед"], "объявление создано один раз, хотя Redis лежит"


# ==================== Запросы к таблице miniapp_attempts ====================
#
# Настоящей базы в тестах нет, поэтому проверяем ветки Python-логики на фейковом
# курсоре: именно здесь легко ошибиться в разборе строки или в порядке запросов.

class _AttemptCursor:
    """Курсор: отдаёт строку на RETURNING, дальше — найденное объявление."""

    def __init__(self, inserted: bool, listing_id=None, rowcount: int = 0):
        self.inserted = inserted
        self.listing_id = listing_id
        self.rowcount = rowcount
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        sql = self.executed[-1][0] if self.executed else ""
        if "RETURNING" in sql:
            # INSERT вернул строку только если ключ действительно заняли.
            return {"attempt_key": "k"} if self.inserted else None
        return {"listing_id": self.listing_id}


class _AttemptCtx:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *exc):
        return False


def test_claim_attempt_key_in_database(monkeypatch):
    import models

    # Новая попытка: INSERT ... ON CONFLICT ... RETURNING вернул строку.
    fresh = _AttemptCursor(inserted=True)
    monkeypatch.setattr(models, "db_cursor", lambda: _AttemptCtx(fresh))

    assert models.claim_attempt_key("k", 600) == (True, None)
    sql = " ".join(statement for statement, _params in fresh.executed)
    assert "ON CONFLICT" in sql and "DO NOTHING" in sql
    assert "make_interval" in sql, "срок жизни ключа задаётся параметром"

    # Повтор: вставить не удалось, SELECT отдал объявление этой попытки.
    repeated = _AttemptCursor(inserted=False, listing_id=42)
    monkeypatch.setattr(models, "db_cursor", lambda: _AttemptCtx(repeated))

    assert models.claim_attempt_key("k", 600) == (False, 42)


def test_remember_release_and_purge_attempts(monkeypatch):
    import models

    executed = []

    class Cursor(_AttemptCursor):
        def __init__(self):
            super().__init__(inserted=False, rowcount=3)
            self.executed = executed

    monkeypatch.setattr(models, "db_cursor", lambda: _AttemptCtx(Cursor()))

    models.remember_attempt_key("k", 42, 600)
    models.release_attempt_key("k")
    assert models.purge_expired_attempts() == 3

    remember_sql, remember_params = executed[0]
    assert "listing_id" in remember_sql and "ON CONFLICT" in remember_sql
    assert remember_params == ("k", 42, 600)

    assert "DELETE FROM miniapp_attempts" in executed[1][0]
    assert executed[1][1] == ("k",)

    assert "expires_at < NOW()" in executed[2][0]


# ==================== Согласие: одна запись на две галочки ====================

def test_consent_saves_both_kinds_in_one_call(monkeypatch):
    """Две галочки — один запрос: параллельные читали состояние до коммита."""
    saved = {}
    monkeypatch.setattr(
        miniapp_api, "set_user_consents",
        lambda uid, kinds, version: saved.update(user=uid, kinds=list(kinds)),
    )

    status, data = request(
        "POST", "/api/miniapp/consent",
        headers={"X-Init-Data": make_init_data()},
        json_body={"kinds": ["pd", "offer"], "accepted": True},
    )

    assert status == 200, data
    assert saved["kinds"] == ["pd", "offer"]
    assert data["consent"] is True


def test_consent_accepts_single_kind(monkeypatch):
    """Старый формат с одной отметкой продолжает работать."""
    saved = []
    monkeypatch.setattr(
        miniapp_api, "set_user_consents",
        lambda uid, kinds, version: saved.append(list(kinds)),
    )

    status, _data = request(
        "POST", "/api/miniapp/consent",
        headers={"X-Init-Data": make_init_data()},
        json_body={"kind": "pd", "accepted": True},
    )

    assert status == 200
    assert saved == [["pd"]]


def test_consent_rejects_unknown_kind(monkeypatch):
    called = []
    monkeypatch.setattr(miniapp_api, "set_user_consents",
                        lambda uid, kinds, version: called.append(kinds))

    status, data = request(
        "POST", "/api/miniapp/consent",
        headers={"X-Init-Data": make_init_data()},
        json_body={"kinds": ["nope"], "accepted": True},
    )

    assert status == 400
    assert data["error"] == "invalid"
    assert called == []


def test_set_user_consents_writes_both_columns(monkeypatch):
    """Обе отметки пишутся одним SQL: иначе между ними видно «полусогласие»."""
    import models

    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append((sql, params))

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    models.set_user_consents(7, ["pd", "offer"], "2026-10-25")

    sql, params = executed[0]
    assert len(executed) == 1, "один запрос, а не два"
    assert "consent_pd_at" in sql and "consent_offer_at" in sql
    assert params[0] == 7

    executed.clear()
    models.set_user_consents(7, ["nope"], "2026-10-25")
    assert executed == [], "неизвестный тип ничего не пишет"


def test_listing_cities_use_system_name(monkeypatch):
    """В MAX канал может называться «Объявления Москвы», а в системе — «Москва»."""
    import models

    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append(sql)

        def fetchall(self):
            return [{"listing_id": 5, "city": "Москва"}]

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    assert models.get_listing_cities([5]) == {5: ["Москва"]}
    assert "COALESCE(NULLIF(c.city, ''), c.title)" in executed[0]


def test_listing_limit_is_twenty(monkeypatch):
    import models
    from config import MAX_LISTINGS_PER_SELLER

    assert MAX_LISTINGS_PER_SELLER == 20, "лимит поднят с 5 до 20"

    monkeypatch.setattr(models, "count_active_listings", lambda uid: 19)
    assert models.can_create_listing(1) is True

    monkeypatch.setattr(models, "count_active_listings", lambda uid: 20)
    assert models.can_create_listing(1) is False

    monkeypatch.setattr(models, "count_active_listings", lambda uid: 19)
    assert models.can_create_listing(1) is True


def test_similar_searches_all_cities_and_keeps_the_listing(monkeypatch):
    """«Похожие» — это каталог: все города + категория исходного объявления."""
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "category_id": 7, "title": "Замиокулькас",
    })
    monkeypatch.setattr(miniapp_api, "get_category", lambda cid: {"name": "Растения"})
    monkeypatch.setattr("models.get_category_descendants", lambda cid: [7, 8])

    called = {}

    def fake_search(category_id=None, words=None, exclude=None, limit=50,
                    category_ids=None):
        called.update(category_id=category_id, category_ids=category_ids)
        return [{"listing_id": 42, "title": "Роза", "price": 400}]

    monkeypatch.setattr("models.search_listings_across_channels", fake_search)

    status, data = request(
        "GET", "/api/miniapp/catalog?similar_to=42",
        headers={"X-Init-Data": make_init_data()},
    )

    assert status == 200, data
    assert called["category_ids"] == [7, 8], "раздел целиком, как в каталоге"
    assert called["category_id"] is None
    assert [item["id"] for item in data["items"]] == [42], (
        "само объявление из подборки не убираем"
    )
    assert data["header"]["title"] == "Похожие объявления"
    assert "все города" in data["header"]["subtitle"]


def test_similar_without_category_shows_everything(monkeypatch):
    """У объявления нет категории — показываем каталог, а не пустоту."""
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "category_id": None, "title": "Плед",
    })
    monkeypatch.setattr(miniapp_api, "get_category", lambda cid: {})
    called = {}

    def fake_search(category_id=None, words=None, exclude=None, limit=50,
                    category_ids=None):
        called.update(category_id=category_id, category_ids=category_ids)
        return [{"listing_id": 5, "title": "Плед", "price": 500}]

    monkeypatch.setattr("models.search_listings_across_channels", fake_search)

    status, data = request(
        "GET", "/api/miniapp/catalog?similar_to=5",
        headers={"X-Init-Data": make_init_data()},
    )

    assert status == 200, data
    assert called["category_id"] is None and called["category_ids"] is None
    assert [item["id"] for item in data["items"]] == [5]


def test_similar_screen_has_a_way_back():
    """Из подборки «Похожие» можно вернуться в обычный каталог, а не только вкладкой."""
    status, data = request("GET", "/app")

    assert status == 200
    assert 'id="similarExit"' in data["raw"]


def test_photo_input_allows_multiple_files():
    """Пачка фото: иначе человек добавляет по одной штуке."""
    status, data = request("GET", "/app")

    assert status == 200
    html = data["raw"]
    tag = html.split('id="photoInput"')[1].split(">")[0]
    assert "multiple" in tag


def test_rename_channel_city_does_not_touch_max_title(monkeypatch):
    """«Переименовать» меняет системное название, имя канала в MAX не трогает."""
    import models

    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append((sql, params))

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    models.rename_channel_city(-100, "Москва")

    sql, params = executed[0]
    assert "SET city = %s" in sql and "title" not in sql
    assert params == ("Москва", -100)

    executed.clear()
    models.rename_channel_city(-100, "М" * 140)
    _sql, params = executed[0]
    assert len(params[0]) == 100, "city — VARCHAR(100), длинное имя обрезаем"


def test_max_title_change_does_not_touch_city(monkeypatch):
    """Переименование в MAX обновляет только имя канала в MAX."""
    import models

    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append((sql, params))

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    models.update_channel_title(-100, "Объявления Москвы")

    sql, params = executed[0]
    assert "SET title = %s" in sql and "city" not in sql
    assert params == ("Объявления Москвы", -100)


def test_upsert_user_keeps_known_username(monkeypatch):
    """Мини-приложение не присылает ник — он не должен затирать сохранённый."""
    import models

    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append(sql)

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    models.upsert_user(7, None)

    assert "COALESCE(EXCLUDED.username, users.username)" in executed[0]


# ==================== Сверка оплаты по возвращении ====================

def _pending_payment(**overrides):
    payment = {
        "payment_id": 77, "user_id": USER_ID, "listing_id": 42,
        "kind": "promotion", "days": 3, "amount": 99, "external_id": "ext-1",
        "status": "pending",
    }
    payment.update(overrides)
    return payment


def _sync_request():
    return request(
        "POST", "/api/miniapp/payments/sync",
        headers={"X-Init-Data": make_init_data()},
        setup=lambda app: app.update({"max_api": object()}),
        json_body={},
    )


def test_payments_sync_activates_a_paid_request(monkeypatch):
    """Вебхук мог не дойти — сверяемся с ЮKassa сами и включаем услугу."""
    monkeypatch.setattr(miniapp_api.payment_api, "yookassa_enabled", lambda: True)
    monkeypatch.setattr(miniapp_api, "get_pending_payments_for_user",
                        lambda uid, limit=10: [_pending_payment()])

    async def confirmed(external_id):
        return {"status": "succeeded", "amount": {"value": "99.00"}}

    monkeypatch.setattr(miniapp_api.payment_api, "fetch_yookassa_payment", confirmed)
    activated = []

    async def fake_activate(api, payment):
        activated.append(payment["payment_id"])
        return True

    monkeypatch.setattr("utils.billing.activate_paid_payment", fake_activate)

    status, data = _sync_request()

    assert status == 200, data
    assert data == {"checked": 1, "activated": 1}
    assert activated == [77]


def test_payments_sync_leaves_unpaid_requests(monkeypatch):
    monkeypatch.setattr(miniapp_api.payment_api, "yookassa_enabled", lambda: True)
    monkeypatch.setattr(miniapp_api, "get_pending_payments_for_user",
                        lambda uid, limit=10: [_pending_payment()])

    async def not_paid(external_id):
        return {"status": "pending"}

    monkeypatch.setattr(miniapp_api.payment_api, "fetch_yookassa_payment", not_paid)
    called = []
    monkeypatch.setattr("utils.billing.activate_paid_payment",
                        lambda api, payment: called.append(payment))

    status, data = _sync_request()

    assert status == 200
    assert data == {"checked": 1, "activated": 0}
    assert called == []


def test_payments_sync_checks_the_amount(monkeypatch):
    """Чужая сумма не должна включать услугу."""
    monkeypatch.setattr(miniapp_api.payment_api, "yookassa_enabled", lambda: True)
    monkeypatch.setattr(miniapp_api, "get_pending_payments_for_user",
                        lambda uid, limit=10: [_pending_payment()])

    async def other_amount(external_id):
        return {"status": "succeeded", "amount": {"value": "1.00"}}

    monkeypatch.setattr(miniapp_api.payment_api, "fetch_yookassa_payment", other_amount)
    called = []
    monkeypatch.setattr("utils.billing.activate_paid_payment",
                        lambda api, payment: called.append(payment))

    status, data = _sync_request()

    assert data["activated"] == 0
    assert called == []


def test_payments_sync_skips_local_placeholders(monkeypatch):
    """У заявки остался локальный external_id — у провайдера её нет, не дёргаем API."""
    monkeypatch.setattr(miniapp_api.payment_api, "yookassa_enabled", lambda: True)
    monkeypatch.setattr(miniapp_api, "get_pending_payments_for_user",
                        lambda uid, limit=10: [_pending_payment(external_id="p123")])
    called = []

    async def fetch(external_id):
        called.append(external_id)
        return {"status": "succeeded"}

    monkeypatch.setattr(miniapp_api.payment_api, "fetch_yookassa_payment", fetch)

    status, data = _sync_request()

    assert data == {"checked": 1, "activated": 0}
    assert called == []


# ==================== Платные услуги из приложения ====================

def _patch_payments(monkeypatch):
    monkeypatch.setattr(miniapp_api.payment_api, "yookassa_enabled", lambda: True)
    monkeypatch.setattr(miniapp_api, "create_payment", lambda **kwargs: 77)
    monkeypatch.setattr(miniapp_api, "get_payment", lambda pid: {
        "payment_id": pid, "listing_id": 42, "amount": 99, "days": 3,
    })
    monkeypatch.setattr(miniapp_api, "get_pending_payment_for", lambda lid, kind: None)
    monkeypatch.setattr(miniapp_api, "set_payment_external_id", lambda pid, ext: None)
    monkeypatch.setattr(miniapp_api, "mark_payment_cancelled", lambda pid: None)

    async def fake_created(payment, return_url, description):
        return {"id": "ext-1",
                "confirmation": {"confirmation_url": "https://pay.example/1"}}

    monkeypatch.setattr(miniapp_api.payment_api, "create_yookassa_payment", fake_created)


def test_promote_returns_payment_link(monkeypatch):
    _patch_payments(monkeypatch)

    status, data = request(
        "POST", "/api/miniapp/promote",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42, "option": "highlight", "days": 3},
    )

    assert status == 200, data
    assert data["pay_url"] == "https://pay.example/1"
    assert data["amount"] == 99


def test_promote_pin_refuses_busy_channel(monkeypatch):
    from datetime import datetime

    _patch_payments(monkeypatch)
    monkeypatch.setattr(miniapp_api, "get_listing_channel_ids", lambda lid: [-100])
    monkeypatch.setattr(miniapp_api, "get_channel_pin",
                        lambda cid: {"until": datetime(2026, 11, 1, 12, 0)})

    status, data = request(
        "POST", "/api/miniapp/promote",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42, "option": "pin", "days": 3, "channel_id": -100},
    )

    assert status == 409
    assert data["error"] == "pin_busy"
    assert data["until"], "фронт показывает, до какой даты занято"


def test_promote_requires_published_listing(monkeypatch):
    _patch_payments(monkeypatch)
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": USER_ID, "title": "Велосипед",
        "status": "pending",
    })

    status, data = request(
        "POST", "/api/miniapp/promote",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42, "option": "highlight", "days": 3},
    )

    assert status == 409
    assert data["error"] == "not_published"


def test_promote_rejects_unknown_option_and_days(monkeypatch):
    _patch_payments(monkeypatch)

    status, _data = request(
        "POST", "/api/miniapp/promote",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42, "option": "boost", "days": 3},
    )
    assert status == 400

    status, _data = request(
        "POST", "/api/miniapp/promote",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42, "option": "highlight", "days": 5},
    )
    assert status == 400


def test_promote_without_provider_explains(monkeypatch):
    _patch_payments(monkeypatch)
    monkeypatch.setattr(miniapp_api.payment_api, "yookassa_enabled", lambda: False)

    status, data = request(
        "POST", "/api/miniapp/promote",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42, "option": "highlight", "days": 3},
    )

    assert status == 503
    assert data["error"] == "payments_off"


def test_promote_keeps_request_when_provider_fails(monkeypatch):
    """Провайдер не дал ссылку — заявку не закрываем: повтор её переиспользует."""
    _patch_payments(monkeypatch)
    monkeypatch.setattr(miniapp_api, "get_listing_channel_ids", lambda lid: [-100])
    monkeypatch.setattr(miniapp_api, "get_channel_pin", lambda cid: None)
    cancelled = []
    monkeypatch.setattr(miniapp_api, "mark_payment_cancelled",
                        lambda pid: cancelled.append(pid))

    async def no_link(payment, return_url, description):
        return None

    monkeypatch.setattr(miniapp_api.payment_api, "create_yookassa_payment", no_link)

    status, data = request(
        "POST", "/api/miniapp/promote",
        headers={"X-Init-Data": make_init_data()},
        json_body={"listing_id": 42, "option": "pin", "days": 3, "channel_id": -100},
    )

    assert status == 502
    assert data["error"] == "pay"
    assert cancelled == [], "заявка остаётся живой"
