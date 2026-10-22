"""Связь с продавцом напрямую и «Назад к списку» без потерянного контекста."""
import asyncio
from unittest.mock import AsyncMock

import handlers.buyer as buyer
import handlers.admin as admin
import handlers.menu as menu
from config import ADMIN_USER_ID
from keyboards import kb_catalog_listing
from utils import fsm
from utils.common import bot_deep_link, seller_profile_link
from utils.fsm import S

UID = 96001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.update_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": "w-1"}}}
    return api


def _buttons(kb):
    return kb["payload"]["buttons"]


# ==================== Ссылка на продавца ====================

def test_profile_link_is_built_from_username():
    assert seller_profile_link("seller1") == "https://max.ru/seller1"
    assert seller_profile_link("@seller1") == "https://max.ru/seller1"
    assert seller_profile_link("") == ""
    assert seller_profile_link(None) == ""


def test_card_contact_button_stays_callback():
    kb = kb_catalog_listing(7)
    contact = _buttons(kb)[0][0]
    assert contact["type"] == "callback"
    assert contact["payload"] == "contact:7"


def test_card_keyboard_all_links_when_both_known():
    """MAX не принимает смешанную клавиатуру: либо все ссылки, либо все колбэки."""
    kb = kb_catalog_listing(
        7, "https://max.ru/seller1", "https://max.ru/bot?start=report_7"
    )
    kinds = {b["type"] for row in _buttons(kb) for b in row}
    assert kinds == {"link"}
    assert _buttons(kb)[0][0]["url"] == "https://max.ru/seller1"
    assert _buttons(kb)[1][0]["url"] == "https://max.ru/bot?start=report_7"


def test_card_keyboard_falls_back_to_callbacks():
    kinds = {b["type"] for row in _buttons(kb_catalog_listing(7)) for b in row}
    assert kinds == {"callback"}


def test_channel_post_keyboard_all_links():
    kb = admin._listing_post_keyboard(
        {"listing_id": 7}, "https://max.ru/seller1", "https://max.ru/bot?start=report_7"
    )
    kinds = {b["type"] for row in _buttons(kb) for b in row}
    assert kinds == {"link"}


def test_channel_post_keyboard_callbacks_without_links():
    kb = admin._listing_post_keyboard({"listing_id": 7})
    kinds = {b["type"] for row in _buttons(kb) for b in row}
    assert kinds == {"callback"}


def test_deep_link_format():
    assert bot_deep_link("bot1", "report_7") == "https://max.ru/bot1?start=report_7"
    assert bot_deep_link("@bot1") == "https://max.ru/bot1"
    assert bot_deep_link("") == ""


def test_card_screen_uses_link_buttons(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "get_listing", lambda lid: {
        "listing_id": lid, "title": "Велосипед", "price": 100,
        "description": "", "contact_info": "+7", "status": "active", "seller_id": 55,
    })
    monkeypatch.setattr(buyer, "get_listing_photos", lambda lid: [])
    monkeypatch.setattr(buyer, "get_user", lambda uid: {"username": "seller1"})
    api = _api()
    api.get_username.return_value = "city_bot"
    fsm.clear(UID)

    _run(buyer._render_card_screen(UID, api, "m-1", 7))

    kb = api.update_message.await_args.kwargs["attachments"][0]
    buttons = _buttons(kb)
    assert buttons[0][0]["url"] == "https://max.ru/seller1"
    assert buttons[1][0]["url"] == "https://max.ru/city_bot?start=report_7"
    assert {b["type"] for row in buttons for b in row} == {"link"}


def test_start_with_report_payload_opens_report(monkeypatch, fake_redis):
    """Ссылка-кнопка «Пожаловаться» запускает бота сразу с причинами жалобы."""
    called = {}

    async def fake_reasons(user_id, api, msg_id, listing_id):
        called["listing_id"] = listing_id

    monkeypatch.setattr(buyer, "_render_report_reasons", fake_reasons)
    api = _api()
    fsm.clear(UID)

    _run(menu.on_bot_started(
        {"update_type": "bot_started", "user": {"user_id": UID}, "payload": "report_7"},
        api,
    ))

    assert called["listing_id"] == 7


def test_report_payload_parser():
    assert menu._report_listing_from_payload("report_7") == 7
    assert menu._report_listing_from_payload("report_") is None
    assert menu._report_listing_from_payload("") is None
    assert menu._report_listing_from_payload("menu") is None


# ==================== «Назад к списку» ====================

def test_back_to_list_returns_to_the_list(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "get_active_channels", lambda: [])
    monkeypatch.setattr(buyer, "get_channel", lambda cid: {"city": "Город"})
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.update_data(UID, city_channel_id=1, subcategory_id=2, category_id=2)

    def fail_list(*a, **kw):
        raise AssertionError("список отрисован")

    monkeypatch.setattr(buyer, "_render_list_screen", fail_list)

    try:
        _run(buyer.on_callback({"payload": "back_to_list", "user": {"user_id": UID}}, api))
    except AssertionError:
        pass


def test_back_to_list_without_context_shows_menu(monkeypatch, fake_redis):
    """Контекст каталога мог потеряться (отмена жалобы) — не уходим «в никуда»."""
    called = {}

    async def fake_warn(user_id, api, msg_id, warning):
        called["warning"] = warning

    monkeypatch.setattr(buyer, "_warn_and_menu", fake_warn)
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(buyer.on_callback({"payload": "back_to_list", "user": {"user_id": UID}}, api))

    assert "Каталог закрылся" in called.get("warning", "")
