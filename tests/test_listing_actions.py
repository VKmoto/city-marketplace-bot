"""Кнопки поста: обе ведут в мини-приложение — подача и похожие объявления."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
from config import ADMIN_USER_ID
from keyboards import kb_catalog_listing, kb_similar_listings
from utils import fsm
from utils.common import extract_phone, listing_post_text, mini_app_link, phone_text
from utils.fsm import S

UID = 94001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.update_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    return api


def _buttons(kb):
    return kb["payload"]["buttons"]


# ==================== Контакты в тексте ====================

def test_phone_with_spaces_and_dashes():
    assert extract_phone("+7 938 404-44-19") == "tel:+79384044419"


def test_phone_without_plus_and_leading_eight():
    assert extract_phone("89384044419") == "tel:+79384044419"
    assert extract_phone("79384044419") == "tel:+79384044419"


def test_phone_text_is_human_readable():
    assert phone_text("+7 938 404-44-19") == "+79384044419"


def test_all_contacts_stay_in_the_text():
    listing = {"title": "Велосипед", "price": 100, "contact_info": "+7 938 404-44-19",
               "contact_shared": True}
    assert "+7 938 404-44-19" in listing_post_text(listing)


# ==================== Кнопки ====================

def test_post_has_submit_and_similar_links():
    create_link = mini_app_link("bot", "create")
    similar_link = mini_app_link("bot", "similar_5")
    kb = admin._listing_post_keyboard({"listing_id": 5}, create_link, similar_link)
    rows = _buttons(kb)
    assert rows[0][0]["type"] == "link", "из канала надёжнее ссылка, а не колбэк"
    assert rows[0][0]["url"] == "https://max.ru/bot?startapp=similar_5"
    assert "Похожие" in rows[0][0]["text"]
    assert rows[1][0]["type"] == "link"
    assert rows[1][0]["url"] == "https://max.ru/bot?startapp=create"
    assert "Подать" in rows[1][0]["text"]


def test_deep_link_opens_mini_app():
    """Кнопка «Подать объявление» должна открывать мини-приложение, а не чат."""
    assert mini_app_link("bot", "create") == "https://max.ru/bot?startapp=create"
    assert mini_app_link("bot") == "https://max.ru/bot?startapp"
    assert mini_app_link("", "create") == ""


def test_post_falls_back_to_callbacks_without_links():
    rows = _buttons(admin._listing_post_keyboard({"listing_id": 5}))
    assert rows[0][0]["payload"] == "similar:5"
    assert rows[1][0]["payload"] == "seller_start", "без ссылки — вход в подачу через бота"


def test_similar_callback_is_routed_to_buyer():
    from handlers.router import CALLBACK_ROUTES

    prefixes = [p for p, _ in CALLBACK_ROUTES]
    assert "similar:" in prefixes, "иначе нажатие теряется без ответа"


def test_no_tel_or_mailto_links_in_keyboards():
    for kb in (
        admin._listing_post_keyboard({"listing_id": 5}, "https://max.ru/x"),
        kb_catalog_listing(5, "https://max.ru/x"),
    ):
        urls = [b.get("url", "") for row in _buttons(kb) for b in row]
        assert all(u.startswith("https://") for u in urls if u)


def test_card_has_similar_button():
    rows = _buttons(kb_catalog_listing(7, "https://max.ru/bot?start=report_7"))
    assert rows[0][0]["payload"] == "similar:7"
    assert rows[1][0]["url"] == "https://max.ru/bot?start=report_7"
    assert rows[-1][0]["payload"] == "back_to_list"


def test_similar_keyboard_lists_titles_and_back():
    kb = kb_similar_listings(
        [{"listing_id": 1, "title": "Велосипед"}, {"listing_id": 2, "title": "Самокат"}], 7
    )
    payloads = [b["payload"] for row in _buttons(kb) for b in row]
    assert payloads == ["buyer_card:1", "buyer_card:2", "buyer_card:7"]


# ==================== Экран похожих ====================

def _listing(lid=7, category=3, seller=777, title="Велосипед"):
    return {"listing_id": lid, "category_id": category, "seller_id": seller,
            "title": title, "price": 100, "description": "", "contact_info": "+7",
            "status": "active"}


def test_similar_screen_uses_all_cities_and_section(monkeypatch, fake_redis):
    """Как в приложении: раздел целиком, все города, исходное объявление остаётся."""
    monkeypatch.setattr(buyer, "get_listing", lambda lid: _listing(lid))
    monkeypatch.setattr(buyer, "get_listing_channel_ids", lambda lid: [10])
    monkeypatch.setattr(buyer, "get_category", lambda cid: {"name": "Спорт"})
    monkeypatch.setattr(buyer, "get_category_descendants", lambda cid: [3, 4])
    called = {}

    def fake_search(category_id=None, words=None, exclude=None, limit=10,
                    category_ids=None):
        called.update(category_id=category_id, category_ids=category_ids)
        return [
            _listing(7), _listing(8, title="Самокат"), _listing(9, title="Гироскутер"),
        ]

    monkeypatch.setattr(buyer, "search_listings_across_channels", fake_search)
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(buyer.on_callback({"payload": "similar:7", "user": {"user_id": UID}}, api))

    text = api.update_message.await_args.args[1]
    assert "Похожие объявления" in text
    assert "Спорт" in text and "все города" in text
    assert called["category_ids"] == [3, 4], "раздел вместе с вложенными"
    kb = api.update_message.await_args.kwargs["attachments"][0]
    payloads = [b["payload"] for row in _buttons(kb) for b in row]
    assert "buyer_card:8" in payloads and "buyer_card:9" in payloads
    assert payloads[-1] == "buyer_card:7", "назад в карточку"


def test_similar_without_others_shows_menu(monkeypatch, fake_redis):
    called = {}

    async def fake_warn(user_id, api, msg_id, warning):
        called["warning"] = warning

    monkeypatch.setattr(buyer, "get_listing", lambda lid: _listing(lid))
    monkeypatch.setattr(buyer, "get_listing_channel_ids", lambda lid: [10])
    monkeypatch.setattr(buyer, "get_category_descendants", lambda cid: [3])
    monkeypatch.setattr(buyer, "search_listings_across_channels",
                        lambda category_id=None, words=None, exclude=None, limit=10,
                        category_ids=None: [])
    monkeypatch.setattr(buyer, "_warn_and_menu", fake_warn)
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "similar:7", "user": {"user_id": UID}}, api))

    assert "Похожих объявлений пока нет" in called.get("warning", "")


def test_edit_menu_has_cities_button():
    """В правке у продавца есть выбор городов."""
    from keyboards import kb_listing_edit_fields

    payloads = [
        b["payload"] for row in _buttons(kb_listing_edit_fields(7)) for b in row
    ]
    assert "editf_cities:7" in payloads


def test_seller_edit_cities_applies_the_new_set(monkeypatch, fake_redis):
    """Смена городов из бота: новый город ждёт проверки, прежние посты не трогаем."""
    import handlers.seller as seller

    monkeypatch.setattr(seller, "_own_listing",
                        lambda uid, lid: {"listing_id": lid, "title": "Плед"})
    monkeypatch.setattr(seller, "get_listing_channel_ids", lambda lid: [-100])
    monkeypatch.setattr(seller, "get_active_channels", lambda: [
        {"channel_id": -100, "city": "Москва", "is_active": True, "is_paused": False},
        {"channel_id": -200, "city": "Сочи", "is_active": True, "is_paused": False},
    ])
    monkeypatch.setattr(seller, "get_pins_for_listings", lambda ids: {})
    added, removed, moderated, hidden = [], [], [], []
    monkeypatch.setattr(seller, "add_listing_channel",
                        lambda lid, cid: added.append(cid))
    monkeypatch.setattr(seller, "remove_listing_channel",
                        lambda lid, cid: removed.append(cid))
    monkeypatch.setattr(seller, "send_listing_to_moderation",
                        lambda lid: moderated.append(lid))
    monkeypatch.setattr(seller, "_hide_channel_posts",
                        lambda api, lid: asyncio.sleep(0, result=hidden.append(lid)))
    monkeypatch.setattr(seller, "_notify_moderators_about_edit",
                        lambda api, lid, title: asyncio.sleep(0))
    monkeypatch.setattr(seller, "get_listing_post_targets", lambda lid: [
        {"channel_id": -100, "message_id": "m-100"},
    ])
    notified = []
    monkeypatch.setattr(seller.notify, "notify_channel_staff",
                        lambda api, cid, text, *a, **k: asyncio.sleep(0, result=notified.append(cid)))
    shown = {}

    async def fake_manage(user_id, api, msg_id, lid):
        shown["lid"] = lid

    monkeypatch.setattr(seller, "_render_listing_manage", fake_manage)
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.update_data(UID, edit_listing_id=7, edit_cities=[-100, -200])

    _run(seller._apply_edit_cities(UID, api, "m-1", 7))

    assert added == [-200], "новый город добавлен"
    assert removed == []
    assert hidden == [], "посты в прежних городах остаются"
    assert moderated == [], "всё объявление заново не проверяем"
    assert notified == [-200], "модератор нового города узнал о проверке"
    assert shown == {"lid": 7}


def test_seller_edit_cities_refuses_empty_selection(monkeypatch, fake_redis):
    import handlers.seller as seller

    monkeypatch.setattr(seller, "_own_listing", lambda uid, lid: _listing(lid))
    monkeypatch.setattr(seller, "get_listing_channel_ids", lambda lid: [-100])
    monkeypatch.setattr(seller, "get_active_channels", lambda: [
        {"channel_id": -100, "city": "Москва", "is_active": True, "is_paused": False},
    ])
    monkeypatch.setattr(seller, "get_pins_for_listings", lambda ids: {})
    called = []

    async def fake_warn(api, user_id, text):
        called.append(text)

    monkeypatch.setattr(seller.notify, "send_warning", fake_warn)
    monkeypatch.setattr(seller, "_render_edit_cities", lambda *args: asyncio.sleep(0))
    monkeypatch.setattr(seller, "get_listing_photos", lambda lid: [])
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.update_data(UID, edit_listing_id=7, edit_cities=[-100])

    _run(seller._apply_edit_cities(UID, api, "m-1", 7))

    assert called == [], "без изменений просто возвращаемся в меню правки"


def test_promotion_keeps_queue_order(monkeypatch):
    """Выделенные стоят в порядке очереди покупки, а не по дате создания."""
    import inspect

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
    models.activate_promotion(7, 3)

    assert "promoted_at = COALESCE(promoted_at, NOW())" in executed[0]
    for function in (models.search_listings_in_channel,
                     models.search_listings_across_channels,
                     models.search_listings_fuzzy):
        assert "l.promoted_at ASC NULLS LAST" in inspect.getsource(function)


def test_similar_works_without_channel(monkeypatch, fake_redis):
    """Подборка идёт по всем городам — канал объявления для неё не нужен."""
    monkeypatch.setattr(buyer, "get_listing", lambda lid: _listing(lid))
    monkeypatch.setattr(buyer, "get_listing_channel_ids", lambda lid: [])
    monkeypatch.setattr(buyer, "get_category", lambda cid: {"name": "Спорт"})
    monkeypatch.setattr(buyer, "get_category_descendants", lambda cid: [3])
    monkeypatch.setattr(
        buyer, "search_listings_across_channels",
        lambda category_id=None, words=None, exclude=None, limit=10, category_ids=None: [
            _listing(8, title="Самокат"),
        ],
    )
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(buyer.on_callback({"payload": "similar:7", "user": {"user_id": UID}}, api))

    kb = api.update_message.await_args.kwargs["attachments"][0]
    payloads = [b["payload"] for row in _buttons(kb) for b in row]
    assert "buyer_card:8" in payloads


def test_start_with_similar_payload_opens_similar(monkeypatch, fake_redis):
    """Ссылка ?start=similar_<id> из поста канала открывает похожие объявления."""
    import handlers.menu as menu

    called = {}

    async def fake_similar(user_id, api, msg_id, listing_id):
        called["listing_id"] = listing_id

    monkeypatch.setattr(buyer, "_render_similar", fake_similar)
    api = _api()
    fsm.clear(UID)

    _run(menu.on_bot_started(
        {"update_type": "bot_started", "user": {"user_id": UID}, "payload": "similar_7"},
        api,
    ))

    assert called["listing_id"] == 7


def test_start_payload_parser():
    import handlers.menu as menu

    assert menu._start_payload_target("similar_7") == ("similar", 7)
    assert menu._start_payload_target("report_7") == ("report", 7)
    assert menu._start_payload_target("similar_") is None
    assert menu._start_payload_target("menu") is None


def test_similar_sets_catalog_context_for_back(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "get_listing", lambda lid: _listing(lid))
    monkeypatch.setattr(buyer, "get_listing_channel_ids", lambda lid: [10])
    monkeypatch.setattr(buyer, "get_category", lambda cid: {"name": "Спорт"})
    monkeypatch.setattr(buyer, "get_category_descendants", lambda cid: [3])
    monkeypatch.setattr(
        buyer, "search_listings_across_channels",
        lambda category_id=None, words=None, exclude=None, limit=10, category_ids=None: [
            _listing(8, title="Самокат"),
        ],
    )
    api = _api()
    fsm.clear(UID)

    _run(buyer.on_callback({"payload": "similar:7", "user": {"user_id": UID}}, api))

    state, data, _ = fsm.get_state(UID)
    assert state == S.BUYER_LIST
    assert data.get("city_channel_id") == 10
    assert data.get("category_id") == 3
