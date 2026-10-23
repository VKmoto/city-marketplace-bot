"""Поиск по словам: морфология, поиск по всем городам, игнор раздела."""
import asyncio
from unittest.mock import AsyncMock

import handlers.buyer as buyer
import models
from utils import fsm
from utils.fsm import S

UID = 90001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.update_message.return_value = True
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    return api


def _listing(title="Саженец сортовой розы Амнезия"):
    return {"listing_id": 7, "title": title, "price": 400, "description": "сорт Амнезия",
            "contact_info": "+7", "is_promoted": False}


# ==================== Морфология ====================

def test_stem_matches_other_endings():
    """«Роза» должна находить «Розы», а регистр не должен мешать."""
    assert models._search_like("Роза") == "%роз%"
    assert models._search_like("Амнезия") == "%амнези%"
    assert models._search_like("роза") == models._search_like("Роза")


def test_short_words_are_not_truncated():
    assert models._search_like("ус") == "%ус%"
    assert models._search_like("") == "%%"


def test_search_blob_is_lowercase():
    """Нормализация считается в Python: ILIKE в Postgres зависит от коллации."""
    assert models.search_blob("Роза", "Сорт Амнезия") == "роза сорт амнезия"
    assert models.search_blob(None, None) == ""
    assert models.search_blob("Велосипед", None) == "велосипед"


# ==================== Поиск без выбранного города ====================

def test_search_without_city_searches_all_cities(monkeypatch, fake_redis):
    called = {}

    def fake_search(category_id=None, search_words=None, exclude_words=None,
                    limit=10, offset=0, category_ids=None):
        called["words"] = search_words
        return [_listing()]

    monkeypatch.setattr(buyer, "search_listings_across_channels", fake_search)
    monkeypatch.setattr(buyer, "count_listings_across_channels", lambda *a, **kw: 1)
    monkeypatch.setattr(buyer, "get_channel", lambda cid: None)
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.BUYER_LIST)
    fsm.update_data(UID, search_words=["Роза"], page=0)

    _run(buyer._render_list_screen(UID, api, "m-1"))

    assert called["words"] == ["Роза"]
    text = api.update_message.await_args.args[1]
    assert "всем городам" in text


def test_search_ignores_selected_category(monkeypatch, fake_redis):
    """Ищем по всему городу: иначе роза в другом разделе не находится."""
    captured = {}

    def fake_search(channel_id, category_id=None, search_words=None,
                    exclude_words=None, limit=10, offset=0, category_ids=None):
        captured["category"] = category_id
        captured["category_ids"] = category_ids
        return [_listing()]

    monkeypatch.setattr(buyer, "search_listings_in_channel", fake_search)
    monkeypatch.setattr(buyer, "count_search_listings", lambda *a, **kw: 1)
    monkeypatch.setattr(buyer, "get_channel", lambda cid: {"city": "Город"})
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.BUYER_LIST)
    fsm.update_data(UID, city_channel_id=10, category_id=3, subcategory_id=3,
                    search_words=["Амнезия"], subtree=True)

    _run(buyer._render_list_screen(UID, api, "m-1"))

    assert captured["category"] is None, "поиск по словам не должен ограничиваться разделом"
    assert captured["category_ids"] is None


def test_empty_search_result_suggests_another_word(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "search_listings_in_channel", lambda *a, **kw: [])
    monkeypatch.setattr(buyer, "count_search_listings", lambda *a, **kw: 0)
    monkeypatch.setattr(buyer, "get_channel", lambda cid: {"city": "Город"})
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.BUYER_LIST)
    fsm.update_data(UID, city_channel_id=10, search_words=["Зебра"])

    _run(buyer._render_list_screen(UID, api, "m-1"))

    text = api.update_message.await_args.args[1]
    assert "Ничего не нашлось" in text
    assert "другое слово" in text


def test_search_state_parses_query(monkeypatch, fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.BUYER_SEARCH)
    fsm.update_data(UID, city_channel_id=10)
    monkeypatch.setattr(buyer, "_render_list_screen", AsyncMock())

    _run(buyer.on_message({"sender": {"user_id": UID}, "body": {"text": "роза -шиповник"}}, api))

    _, data, _ = fsm.get_state(UID)
    assert data["search_words"] == ["роза"]
    assert data["exclude_words"] == ["шиповник"]


# ==================== Поиск с опечатками (pg_trgm) ====================

def test_fuzzy_fallback_is_used_when_nothing_found(monkeypatch, fake_redis):
    """Точный поиск пуст, триграммы включены — показываем похожие по написанию."""
    monkeypatch.setattr(buyer, "search_listings_in_channel", lambda *a, **kw: [])
    monkeypatch.setattr(buyer, "count_search_listings", lambda *a, **kw: 0)
    monkeypatch.setattr(buyer, "get_channel", lambda cid: {"city": "Город"})
    monkeypatch.setattr(buyer, "trigrams_available", lambda: True)
    monkeypatch.setattr(buyer, "search_listings_fuzzy", lambda *a, **kw: [_listing()])
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.BUYER_LIST)
    fsm.update_data(UID, city_channel_id=10, search_words=["амнизия"])

    _run(buyer._render_list_screen(UID, api, "m-1"))

    text = api.update_message.await_args.args[1]
    assert "найдено 1" in text
    assert "похожие по написанию" in text


def test_search_falls_back_to_other_cities(monkeypatch, fake_redis):
    """Объявление может быть в другом канале — не молчим «ничего не нашлось»."""
    monkeypatch.setattr(buyer, "search_listings_in_channel", lambda *a, **kw: [])
    monkeypatch.setattr(buyer, "count_search_listings", lambda *a, **kw: 0)
    monkeypatch.setattr(buyer, "get_channel", lambda cid: {"city": "Город"})
    monkeypatch.setattr(buyer, "trigrams_available", lambda: False)
    monkeypatch.setattr(buyer, "count_listings_across_channels", lambda *a, **kw: 1)
    monkeypatch.setattr(buyer, "search_listings_across_channels", lambda *a, **kw: [_listing()])
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.BUYER_LIST)
    fsm.update_data(UID, city_channel_id=10, search_words=["Снег"])

    _run(buyer._render_list_screen(UID, api, "m-1"))

    text = api.update_message.await_args.args[1]
    assert "других городах" in text
    kb = api.update_message.await_args.kwargs["attachments"][0]
    payloads = [b["payload"] for row in kb["payload"]["buttons"] for b in row]
    assert "buyer_card:7" in payloads


def test_no_fuzzy_without_trigrams(monkeypatch, fake_redis):
    monkeypatch.setattr(buyer, "search_listings_in_channel", lambda *a, **kw: [])
    monkeypatch.setattr(buyer, "count_search_listings", lambda *a, **kw: 0)
    monkeypatch.setattr(buyer, "get_channel", lambda cid: {"city": "Город"})
    monkeypatch.setattr(buyer, "trigrams_available", lambda: False)
    fuzzy = AsyncMock(return_value=[_listing()])
    monkeypatch.setattr(buyer, "search_listings_fuzzy", fuzzy)
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    fsm.set_state(UID, S.BUYER_LIST)
    fsm.update_data(UID, city_channel_id=10, search_words=["амнизия"])

    _run(buyer._render_list_screen(UID, api, "m-1"))

    assert "Ничего не нашлось" in api.update_message.await_args.args[1]
    fuzzy.assert_not_awaited()


class _FakeCursor:
    def __init__(self, sql_log, fail=False):
        self.sql_log = sql_log
        self.fail = fail

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if self.fail and "CREATE EXTENSION" in str(sql):
            import psycopg2

            raise psycopg2.Error("permission denied")
        self.sql_log.append(str(sql))


class _FakeConn:
    def __init__(self, sql_log, fail=False):
        self.sql_log = sql_log
        self.fail = fail
        self.rolled_back = False

    def cursor(self):
        return _FakeCursor(self.sql_log, self.fail)

    def commit(self):
        pass

    def rollback(self):
        self.rolled_back = True


class _FakePool:
    def __init__(self, conn):
        self.conn = conn

    def getconn(self):
        return self.conn

    def putconn(self, conn):
        pass


def test_trigrams_are_enabled_at_startup(monkeypatch):
    import database

    log = []
    conn = _FakeConn(log)
    monkeypatch.setattr(database, "_pool", _FakePool(conn))

    database._enable_trigrams()

    joined = " ".join(log)
    assert "pg_trgm" in joined
    assert "gin_trgm_ops" in joined


def test_startup_survives_missing_extension_rights(monkeypatch):
    """Без прав на CREATE EXTENSION бот должен просто работать дальше."""
    import database

    log = []
    conn = _FakeConn(log, fail=True)
    monkeypatch.setattr(database, "_pool", _FakePool(conn))

    database._enable_trigrams()   # не должно бросить исключение

    assert conn.rolled_back is True
