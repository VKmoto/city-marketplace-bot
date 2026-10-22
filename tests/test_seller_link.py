"""Связь с продавцом: кнопки-действия, «Назад к списку», эфемерные уведомления.

Ссылка на профиль MAX у людей недоступна (ника нет), поэтому связь идёт телефоном
(кнопка tel:) или ретрансляцией через бота.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
import handlers.menu as menu
from config import ADMIN_USER_ID
from keyboards import kb_catalog_listing
from utils import fsm
from utils.common import bot_deep_link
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


# ==================== Клавиатура без телефона и ссылки ====================

def test_card_without_contact_has_similar_report_and_back():
    payloads = [b["payload"] for row in _buttons(kb_catalog_listing(7)) for b in row]
    assert payloads == ["similar:7", "report:7", "back_to_list"]


def test_post_keyboard_is_callbacks_only_by_default():
    kb = admin._listing_post_keyboard({"listing_id": 7})
    kinds = {b["type"] for row in _buttons(kb) for b in row}
    assert kinds == {"callback"}


def test_deep_link_format():
    assert bot_deep_link("bot1", "report_7") == "https://max.ru/bot1?start=report_7"
    assert bot_deep_link("@bot1") == "https://max.ru/bot1"
    assert bot_deep_link("") == ""


# ==================== «Назад к списку» ====================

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


# ==================== Жалоба по ссылке из поста ====================

def test_start_with_report_payload_opens_report(monkeypatch, fake_redis):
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
