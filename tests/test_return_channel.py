"""Кнопка «Вернуться в канал»: переход из шапки канала и возврат обратно."""
import asyncio
from unittest.mock import AsyncMock

import handlers.menu as menu
from keyboards import kb_main_menu
from utils import fsm

UID = 89001


def _run(coro):
    return asyncio.run(coro)


def _texts(kb):
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _buttons(kb):
    return [b for row in kb["payload"]["buttons"] for b in row]


# ==================== Клавиатура меню ====================

def test_menu_without_channel_has_no_return_button():
    texts = _texts(kb_main_menu(is_admin=True))
    assert not any("Вернуться в канал" in t for t in texts)


def test_menu_gets_return_link_after_my_listings():
    kb = kb_main_menu(is_admin=True, channel_link="https://max.ru/gorod")
    buttons = _buttons(kb)
    labels = [b["text"] for b in buttons]
    idx_return = next(i for i, t in enumerate(labels) if "Вернуться в канал" in t)
    idx_my = next(i for i, t in enumerate(labels) if "Мои объявления" in t)
    assert idx_return == idx_my + 1, "кнопка идёт сразу после «Мои объявления»"
    assert buttons[idx_return]["type"] == "link"
    assert buttons[idx_return]["url"] == "https://max.ru/gorod"


# ==================== Разбор payload ====================

def test_channel_payload_is_parsed():
    assert menu._channel_from_payload("ch_-80393118397122") == -80393118397122
    assert menu._channel_from_payload("ch_10") == 10


def test_other_payloads_are_not_channels():
    assert menu._channel_from_payload("report_7") is None
    assert menu._channel_from_payload("ch_") is None
    assert menu._channel_from_payload("ch_abc") is None


def test_start_from_channel_remembers_it(monkeypatch, fake_redis):
    """Переход из шапки канала запоминает канал, чтобы вернуть человека обратно."""
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "menu-1"}}}
    monkeypatch.setattr(menu, "get_channel", lambda cid: {"link": "https://max.ru/gorod"})
    fsm.clear(UID)

    _run(menu.on_bot_started(
        {"update_type": "bot_started", "user": {"user_id": UID}, "payload": "ch_10"}, api,
    ))

    _, data, _ = fsm.get_state(UID)
    assert data.get("from_channel_id") == 10
    kb = api.send_message.await_args.kwargs["attachments"][0]
    labels = [b["text"] for row in kb["payload"]["buttons"] for b in row]
    assert any("Вернуться в канал" in t for t in labels)


def test_return_link_is_independent_of_interactions(monkeypatch, fake_redis):
    """Кнопка остаётся в меню и после действий в боте (данные не сбрасываются)."""
    monkeypatch.setattr(menu, "get_channel", lambda cid: {"link": "https://max.ru/gorod"})
    fsm.clear(UID)
    fsm.update_data(UID, from_channel_id=10)

    kb = menu.main_menu_keyboard(UID)

    labels = [b["text"] for row in kb["payload"]["buttons"] for b in row]
    assert any("Вернуться в канал" in t for t in labels)


def test_clear_keeps_the_source_channel(fake_redis):
    """«Начать» и команда «меню» чистят сценарий, но канал возврата сохраняют."""
    fsm.clear(UID)
    fsm.set_state(UID, "seller_title", title="черновик")
    fsm.update_data(UID, from_channel_id=10)

    fsm.clear(UID)

    state, data, _ = fsm.get_state(UID)
    assert state == "idle"
    assert data.get("from_channel_id") == 10
    assert data.get("title") is None


# ==================== Обновление шапки при старте ====================

def test_startup_refreshes_the_pinned_header(monkeypatch, fake_redis):
    """Старая шапка ведёт в бота без параметра — перерисовываем её при старте."""
    import bot as bot_module
    import models

    saved = []
    monkeypatch.setattr(models, "get_all_channels_for_admin", lambda: [{"channel_id": 10}])
    monkeypatch.setattr(models, "get_channel", lambda cid: {"channel_id": cid, "link": ""})
    monkeypatch.setattr(
        models, "set_channel_link",
        lambda cid, link, is_public=None: saved.append((cid, link, is_public)),
    )
    api = AsyncMock()
    api.get_username.return_value = "city_bot"
    api.get_chat.return_value = {"link": "https://max.ru/gorod"}
    api.CHANNEL_HEADER_TEXT = "Добро пожаловать в городскую барахолку!"
    api.get_pinned_message.return_value = {"message": {"body": {
        "mid": "h-1", "text": "Добро пожаловать в городскую барахолку!\n\n…",
    }}}

    _run(bot_module._backfill_channel_links(api))

    assert saved == [(10, "https://max.ru/gorod", None)]
    api.update_message.assert_awaited_once()
    mid = api.update_message.await_args.args[0]
    kb = api.update_message.await_args.kwargs["attachments"][0]
    assert mid == "h-1"
    urls = [b.get("url", "") for row in kb["payload"]["buttons"] for b in row]
    # Первая кнопка ведёт в бота с меткой канала, вторая — админу (внешний профиль)
    assert "start=ch_10" in urls[0]
    assert urls[1].startswith("https://max.ru/u/")


def test_startup_skips_foreign_pinned_post(monkeypatch, fake_redis):
    """Закреплённое объявление не трогаем — перерисовываем только шапку."""
    import bot as bot_module
    import models

    monkeypatch.setattr(models, "get_all_channels_for_admin", lambda: [{"channel_id": 10}])
    monkeypatch.setattr(models, "get_channel", lambda cid: {"channel_id": cid, "link": "https://max.ru/gorod"})
    monkeypatch.setattr(models, "set_channel_link", lambda cid, link, is_public=None: None)
    api = AsyncMock()
    api.get_username.return_value = "city_bot"
    api.get_chat.return_value = {"link": "https://max.ru/gorod"}
    api.get_pinned_message.return_value = {"message": {"body": {
        "mid": "l-1", "text": "📦 Продам участок\n💰 5000 ₽",
    }}}

    _run(bot_module._backfill_channel_links(api))

    api.update_message.assert_not_awaited()
