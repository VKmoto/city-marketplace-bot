"""Каналы на паузе: экран выбора города не должен быть пустым.

С живого теста: единственный канал поставили на паузу, после «📝 Подать объявление»
меню молча исчезало — экран выбора города приходил без городов, и «Далее» ничего
не делал.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.seller as seller
from utils import fsm

UID = 909


def _run(coro):
    return asyncio.run(coro)


def _channels(paused: bool, reason: str = "Уехал в отпуск"):
    return [{
        "channel_id": -100, "title": "Тестовый городок", "city": "Геленджик",
        "is_active": True, "is_paused": paused, "pause_reason": reason,
    }]


def _payloads(kb) -> list[str]:
    return [b["payload"] for row in kb["payload"]["buttons"] for b in row]


def _labels(kb) -> list[str]:
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _patch(monkeypatch, channels):
    monkeypatch.setattr(seller, "get_active_channels", lambda: channels)
    monkeypatch.setattr(seller, "is_user_blocked", lambda uid: False)
    monkeypatch.setattr(seller, "can_create_listing", lambda uid: True)
    monkeypatch.setattr(seller, "_extract_source_chat_id", lambda cb: None)


# ==================== Текст объяснения ====================

def test_notice_explains_pause_and_reason(monkeypatch):
    monkeypatch.setattr(seller, "get_active_channels", lambda: _channels(True))

    notice = seller._paused_channels_notice()

    assert notice and "на паузе" in notice
    assert "Тестовый городок" in notice
    assert "Уехал в отпуск" in notice


def test_notice_when_no_channels_at_all(monkeypatch):
    monkeypatch.setattr(seller, "get_active_channels", lambda: [])

    notice = seller._paused_channels_notice()

    assert notice and "не подключил" in notice


def test_no_notice_when_channel_active(monkeypatch):
    monkeypatch.setattr(seller, "get_active_channels", lambda: _channels(False))

    assert seller._paused_channels_notice() is None


# ==================== Экран вместо пустого меню ====================

def test_city_screen_explains_when_all_paused(monkeypatch, fake_redis):
    _patch(monkeypatch, _channels(True))
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_state(UID, seller.S.SELLER_CITY)

    _run(seller._render_city_screen(UID, api, "m-1"))

    call = api.update_message.await_args
    text = call.args[1]
    kb = call.kwargs["attachments"][0]
    assert "на паузе" in text
    assert "Выбери город" not in text, "пустой список городов не показываем"
    assert _payloads(kb) == ["start_menu"]
    assert fsm.get_state(UID)[0] != seller.S.SELLER_CITY, "сценарий сброшен"


def test_seller_start_keeps_menu_and_explains(monkeypatch, fake_redis):
    """Меню не трогаем: никакого «Загружаю…» и удаления экрана."""
    _patch(monkeypatch, _channels(True))
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "menu-1")
    warned = []

    async def fake_warning(api_, user_id, text):
        warned.append(text)
        return True

    monkeypatch.setattr(seller.notify, "send_warning", fake_warning)

    _run(seller.on_callback(
        {"payload": "seller_start", "user": {"user_id": UID}, "callback_id": "cb"}, api
    ))

    assert warned and "на паузе" in warned[0]
    api.send_message.assert_not_awaited()
    api.update_message.assert_not_awaited()
    api.delete_message.assert_not_awaited()


def test_cities_done_after_pause_shows_notice(monkeypatch, fake_redis):
    """Каналы поставили на паузу, пока человек был на экране городов."""
    _patch(monkeypatch, _channels(True))
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_state(UID, seller.S.SELLER_CITY, selected_cities=[-100])
    fsm.set_msg_id(UID, "m-2")

    _run(seller.on_callback(
        {"payload": "cities_done", "user": {"user_id": UID}, "callback_id": "cb"}, api
    ))

    text = api.update_message.await_args.args[1]
    assert "на паузе" in text

# ==================== Пауза и каталог ====================
#
# Пауза останавливает приём новых объявлений, но не показ уже опубликованных:
# иначе «канал на паузе» выключал бы и поиск по нему, а человек видел бы пустоту.

class _SqlCursor:
    def __init__(self):
        self.sql = ""

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchall(self):
        return []

    def fetchone(self):
        return {"c": 0}


class _SqlCtx:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *exc):
        return False


def test_search_across_channels_ignores_pause(monkeypatch):
    import models

    cur = _SqlCursor()
    monkeypatch.setattr(models, "db_cursor", lambda: _SqlCtx(cur))

    models.search_listings_across_channels()

    assert "is_paused" not in cur.sql, "объявления города на паузе должны находиться"
    assert "c.is_active" in cur.sql, "удалённый канал по-прежнему не показываем"


def test_count_across_channels_ignores_pause(monkeypatch):
    import models

    cur = _SqlCursor()
    monkeypatch.setattr(models, "db_cursor", lambda: _SqlCtx(cur))

    models.count_listings_across_channels()

    assert "is_paused" not in cur.sql
