"""Кнопка «Назад» ведёт на предыдущий шаг во всех экранах каталога и подачи."""
import asyncio
from unittest.mock import AsyncMock

import handlers.buyer as buyer
import handlers.seller as seller
from config import ADMIN_USER_ID
from keyboards import kb_catalog_listing, kb_categories_with_search, kb_cities_for_buyer
from utils import fsm
from utils.fsm import S


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb):
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


def _labels(kb):
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _back_button(kb):
    """Первая кнопка, в тексте которой есть «Назад»."""
    for row in kb["payload"]["buttons"]:
        for b in row:
            if "Назад" in b["text"]:
                return b
    return None


# ==================== Каталог (покупатель) ====================

def test_city_screen_has_back_to_menu():
    kb = kb_cities_for_buyer([
        {"channel_id": 1, "city": "Тестовый городок", "is_active": True, "is_paused": False},
    ])
    back = _back_button(kb)
    assert back is not None, "из выбора города должен быть выход"
    assert back["payload"] == "start_menu"


def test_categories_screen_back_returns_to_cities():
    kb = kb_categories_with_search([{"category_id": 1, "name": "Транспорт", "emoji": None}], 1)
    back = _back_button(kb)
    assert back is not None
    assert back["payload"] == "buyer_change_city", "назад — к выбору города"


def test_listing_card_back_returns_to_list():
    kb = kb_catalog_listing(7)
    back = _back_button(kb)
    assert back is not None
    assert back["payload"] == "back_to_list"
    assert "start_menu" not in _payloads(kb), "в карточке достаточно «Назад к списку»"


def test_list_keyboard_back_goes_one_level():
    api = AsyncMock()
    kb = buyer._build_list_keyboard(
        [{"listing_id": 1, "title": "Товар", "price": 100, "is_promoted": False}], 0, 1
    )
    back = _back_button(kb)
    assert back is not None and back["payload"] == "buyer_back_sub"
    assert all("В главное меню" not in label for label in _labels(kb))


# ==================== Подача (продавец) ====================

def test_cities_step_has_back():
    from keyboards import kb_cities_toggle

    kb = kb_cities_toggle(
        [{"channel_id": 1, "city": "Тестовый городок", "is_active": True, "is_paused": False}], []
    )
    back = _back_button(kb)
    assert back is not None and back["payload"] == "cancel"


def test_seller_root_categories_back_goes_to_cities(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "get_active_channels", lambda: [
        {"channel_id": 1, "city": "Тестовый городок", "is_active": True, "is_paused": False},
    ])
    api = AsyncMock()
    api.update_message.return_value = True
    uid = 88001
    fsm.clear(uid)
    fsm.set_msg_id(uid, "m-1")
    fsm.set_state(uid, S.SELLER_CATEGORY)
    fsm.update_data(uid, cat_path=[])

    _run(seller.on_callback({"payload": "back", "user": {"user_id": uid}}, api))

    assert fsm.get_state(uid)[0] == S.SELLER_CITY
    assert "город" in api.update_message.await_args.args[1].lower()


def test_seller_my_listings_exit_is_back(monkeypatch, fake_redis):
    monkeypatch.setattr(seller, "get_seller_listings", lambda uid: [
        {"listing_id": 1, "title": "Товар", "status": "active"},
    ])
    api = AsyncMock()
    api.update_message.return_value = True
    uid = ADMIN_USER_ID
    fsm.clear(uid)

    _run(seller._show_my_listings(uid, api, edit_msg_id="m-1"))

    kb = api.update_message.await_args.kwargs["attachments"][0]
    back = _back_button(kb)
    assert back is not None and back["payload"] == "start_menu"
    assert "В главное меню" not in back["text"]
