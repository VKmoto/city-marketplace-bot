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
    miniapp.reset_queries()
    yield
    miniapp.reset_queries()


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
    monkeypatch.setattr(miniapp_api, "get_listing_cities", lambda ids: {})
    monkeypatch.setattr(miniapp_api, "get_listing_post_targets", lambda lid: [
        {"channel_id": -100, "message_id": "m-1"},
    ])
    monkeypatch.setattr(miniapp_api, "update_listing_field", lambda *a, **k: None)
    monkeypatch.setattr(miniapp_api, "replace_listing_photos", lambda lid, payloads: None)
    monkeypatch.setattr(miniapp_api, "send_listing_to_moderation", lambda lid: None)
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


def test_query_id_is_claimed_once():
    assert miniapp.claim_query("q-42") is True
    assert miniapp.claim_query("q-42") is False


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


def test_submit_rejects_duplicate_query(monkeypatch):
    monkeypatch.setattr(miniapp_api, "has_full_consent", lambda uid, version: True)
    monkeypatch.setattr(miniapp_api, "is_user_blocked", lambda uid: False)
    monkeypatch.setattr(miniapp_api, "can_create_listing", lambda uid: True)
    headers = {"X-Init-Data": make_init_data(query_id="q-dup")}

    request("POST", "/api/miniapp/submit", headers=headers,
            json_body={"cities": [-100], "category_id": 1, "title": "Велосипед"})
    status, data = request("POST", "/api/miniapp/submit", headers=headers,
                           json_body={"cities": [-100], "category_id": 1, "title": "Велосипед"})

    assert status == 409
    assert data["error"] == "duplicate"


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


def test_catalog_similar_excludes_source(monkeypatch):
    monkeypatch.setattr(miniapp_api, "get_listing", lambda lid: {
        "listing_id": lid, "seller_id": USER_ID, "title": "Велосипед",
        "category_id": 11, "status": "active",
    })
    monkeypatch.setattr(miniapp_api, "get_listing_channel_ids", lambda lid: [-100])
    monkeypatch.setattr(miniapp_api, "get_category", lambda cid: {"name": "Спорт"})
    monkeypatch.setattr(
        miniapp_api, "get_listing_cities", lambda ids: {},
    )
    import handlers.miniapp_api as module

    def fake_search(channel_id, category_id=None, words=None, exclude=None, limit=50):
        return [
            {"listing_id": 42, "title": "Велосипед", "price": 1500},
            {"listing_id": 43, "title": "Самокат", "price": 2000},
        ]

    monkeypatch.setattr("models.search_listings_in_channel", fake_search)

    status, data = request(
        "GET", "/api/miniapp/catalog?similar_to=42",
        headers={"X-Init-Data": make_init_data()},
    )

    assert status == 200, data
    assert [item["id"] for item in data["items"]] == [43]
    assert data["header"]["title"] == "Похожие объявления"
    assert data["header"]["subtitle"] == "Спорт"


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
