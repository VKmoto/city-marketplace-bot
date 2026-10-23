"""Дерево категорий: до трёх уровней, на каждом уровне видны его элементы."""
import asyncio
from unittest.mock import AsyncMock

import handlers.admin as admin
import handlers.buyer as buyer
import handlers.seller as seller
from config import ADMIN_USER_ID, MAX_CATEGORY_LEVELS
from keyboards import kb_category_card
from utils import fsm
from utils.fsm import S


def _run(coro):
    return asyncio.run(coro)


def _cat(cid, name, parent=None, emoji=None):
    return {
        "category_id": cid,
        "name": name,
        "parent_id": parent,
        "emoji": emoji,
        "sort_order": 0,
    }


def _payloads(kb):
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


def _texts(kb):
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _last_kb(api):
    return api.update_message.await_args.kwargs["attachments"][0]


def _last_text(api):
    return api.update_message.await_args.args[1]


# ==================== Клавиатура карточки ====================

def test_card_shows_subcategories_as_buttons():
    kb = kb_category_card(1, [_cat(2, "Грузовые"), _cat(3, "Легковые")], level=1)
    payloads = _payloads(kb)
    assert "admin_cat_open:2" in payloads
    assert "admin_cat_open:3" in payloads
    assert any("Грузовые" in text for text in _texts(kb))


def test_card_hides_add_button_on_last_level():
    kb = kb_category_card(9, [], level=MAX_CATEGORY_LEVELS)
    payloads = _payloads(kb)
    assert "admin_cat_sub:9" not in payloads
    # «Назад» на первом уровне ведёт к списку категорий
    assert "admin_cats" in payloads


def test_card_back_goes_to_parent():
    kb = kb_category_card(9, [], level=2, parent_id=4)
    assert "admin_cat_open:4" in _payloads(kb)


# ==================== Админка ====================

def test_admin_card_lists_children_and_path(monkeypatch):
    monkeypatch.setattr(admin, "get_category_path", lambda cid: [_cat(1, "Автомобили")])
    monkeypatch.setattr(
        admin, "get_subcategories", lambda cid: [_cat(2, "Грузовые", 1), _cat(3, "Легковые", 1)]
    )
    api = AsyncMock()

    _run(admin._render_category_card(ADMIN_USER_ID, api, "m1", 1))

    text = _last_text(api)
    assert "Автомобили" in text
    assert "Грузовые" in text and "Легковые" in text, "подкатегории должны быть видны в тексте"
    assert "admin_cat_open:2" in _payloads(_last_kb(api))


def test_admin_card_says_last_level(monkeypatch):
    path = [_cat(1, "Авто"), _cat(2, "Грузовые", 1), _cat(3, "Фуры", 2)]
    monkeypatch.setattr(admin, "get_category_path", lambda cid: path)
    monkeypatch.setattr(admin, "get_subcategories", lambda cid: [])
    api = AsyncMock()

    _run(admin._render_category_card(ADMIN_USER_ID, api, "m1", 3))

    assert "последний уровень" in _last_text(api)
    assert "admin_cat_sub:3" not in _payloads(_last_kb(api))


def test_admin_cannot_add_beyond_max_level(monkeypatch):
    path = [_cat(i, f"уровень {i}") for i in range(1, MAX_CATEGORY_LEVELS + 1)]
    monkeypatch.setattr(admin, "get_category_path", lambda cid: path)
    monkeypatch.setattr(admin, "get_subcategories", lambda cid: [])
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    api = AsyncMock()
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "m1")

    _run(admin.on_callback(
        {"payload": f"admin_cat_sub:{MAX_CATEGORY_LEVELS}", "user": {"user_id": ADMIN_USER_ID}},
        api,
    ))

    assert fsm.get_state(ADMIN_USER_ID)[0] != S.ADMIN_CAT_ADD, "нельзя уходить в ввод названия"
    assert "предел вложенности" in _last_text(api)


# ==================== Продавец ====================

def _seller_tree(monkeypatch):
    tree = {None: [_cat(1, "Транспорт")], 1: [_cat(2, "Авто", 1)], 2: [_cat(3, "Фуры", 2)], 3: []}
    by_id = {1: [_cat(1, "Транспорт")], 2: [_cat(1, "Транспорт"), _cat(2, "Авто", 1)],
             3: [_cat(1, "Транспорт"), _cat(2, "Авто", 1), _cat(3, "Фуры", 2)]}
    monkeypatch.setattr(seller, "get_root_categories", lambda: tree[None])
    monkeypatch.setattr(seller, "get_subcategories", lambda cid: tree.get(cid, []))
    monkeypatch.setattr(seller, "get_category_path", lambda cid: by_id.get(cid, []))


def _click(module, payload, uid):
    api = AsyncMock()
    api.update_message.return_value = True
    _run(module.on_callback({"payload": payload, "user": {"user_id": uid}}, api))
    return api


def test_seller_drills_three_levels_to_leaf(monkeypatch):
    _seller_tree(monkeypatch)
    uid = 501
    fsm.clear(uid)
    fsm.set_msg_id(uid, "m1")

    api = _click(seller, "seller_cat:1", uid)         # 1-й уровень → дети
    assert "Транспорт" in _last_text(api)

    api = _click(seller, "seller_cat:2", uid)         # 2-й уровень → дети
    assert fsm.get_state(uid)[1]["cat_path"] == [1, 2]

    api = _click(seller, "seller_cat:3", uid)         # 3-й уровень — лист
    state, data, _ = fsm.get_state(uid)
    assert state == S.SELLER_TITLE
    assert data["subcategory_id"] == 3, "лист дерева становится категорией объявления"
    assert data["cat_path"] == [1, 2, 3]


def test_seller_back_pops_one_level(monkeypatch):
    _seller_tree(monkeypatch)
    uid = 502
    fsm.clear(uid)
    fsm.set_msg_id(uid, "m1")

    _click(seller, "seller_cat:1", uid)
    _click(seller, "seller_cat:2", uid)
    _click(seller, "seller_cat:3", uid)              # вышли на лист (ввод названия)
    api = _click(seller, "back", uid)                # назад — к уровню 2

    state, data, _ = fsm.get_state(uid)
    assert state == S.SELLER_CATEGORY
    assert data["cat_path"] == [1, 2]
    assert "Транспорт → Авто" in _last_text(api), "видно, где находимся"
    assert "seller_cat:3" in _payloads(_last_kb(api)), "дети уровня 2 снова на кнопках"


# ==================== Покупатель ====================

def _buyer_tree(monkeypatch, listings=None):
    tree = {1: [_cat(2, "Авто", 1), _cat(3, "Мото", 1)], 2: [], 3: []}
    paths = {
        1: [_cat(1, "Транспорт")],
        2: [_cat(1, "Транспорт"), _cat(2, "Авто", 1)],
        3: [_cat(1, "Транспорт"), _cat(3, "Мото", 1)],
    }
    monkeypatch.setattr(buyer, "get_subcategories", lambda cid: tree.get(cid, []))
    monkeypatch.setattr(buyer, "get_category_path", lambda cid: paths.get(cid, []))
    monkeypatch.setattr(buyer, "get_channel", lambda cid: None)
    monkeypatch.setattr(buyer, "get_category_descendants", lambda cid: [2, 20, 21])
    monkeypatch.setattr(buyer, "count_search_listings", lambda *a, **kw: 1)
    found = listings or [{
        "listing_id": 7, "title": "Фура", "price": 100, "description": "",
        "contact_info": "+7", "is_promoted": False,
    }]
    calls = {}

    def fake_search(*args, **kwargs):
        calls.update(kwargs)
        return found

    monkeypatch.setattr(buyer, "search_listings_in_channel", fake_search)
    # Поиск без выбранного города идёт по всем активным каналам
    monkeypatch.setattr(buyer, "count_listings_across_channels", lambda *a, **kw: 1)
    monkeypatch.setattr(buyer, "search_listings_across_channels", fake_search)
    return calls


def test_buyer_sees_subcategories_and_all_button(monkeypatch):
    _buyer_tree(monkeypatch)
    uid = 601
    fsm.clear(uid)
    fsm.set_msg_id(uid, "m1")

    api = _click(buyer, "buyer_cat:1", uid)

    text = _last_text(api)
    kb = _last_kb(api)
    assert "Транспорт" in text, "видно, в каком разделе находимся"
    labels = _texts(kb)
    assert any("Авто" in label for label in labels), "элементы уровня — кнопками"
    assert any("Мото" in label for label in labels)
    assert "buyer_subcat:2" in _payloads(kb)
    assert "buyer_all:1" in _payloads(kb), "должна быть кнопка «всё в разделе»"


def test_buyer_all_uses_whole_subtree(monkeypatch):
    calls = _buyer_tree(monkeypatch)
    uid = 602
    fsm.clear(uid)
    fsm.set_msg_id(uid, "m1")

    _click(buyer, "buyer_all:1", uid)

    assert calls.get("category_ids") == [2, 20, 21], "фильтр должен включать все вложенные"
    assert fsm.get_state(uid)[0] == S.BUYER_LIST


def test_buyer_leaf_opens_list(monkeypatch):
    _buyer_tree(monkeypatch)
    uid = 603
    fsm.clear(uid)
    fsm.set_msg_id(uid, "m1")

    _click(buyer, "buyer_cat:1", uid)
    _click(buyer, "buyer_subcat:2", uid)     # у узла 2 детей нет → список

    assert fsm.get_state(uid)[0] == S.BUYER_LIST


def test_buyer_back_goes_one_level_up(monkeypatch):
    _buyer_tree(monkeypatch)
    uid = 604
    fsm.clear(uid)
    fsm.set_msg_id(uid, "m1")

    _click(buyer, "buyer_cat:1", uid)
    _click(buyer, "buyer_subcat:3", uid)     # лист → список
    api = _click(buyer, "back", uid)         # назад → дети узла 1

    state, data, _ = fsm.get_state(uid)
    assert state == S.BUYER_SUBCATEGORY
    assert data["cat_path"] == [1]
    assert any("Мото" in label for label in _texts(_last_kb(api))), "снова видим детей уровня"
