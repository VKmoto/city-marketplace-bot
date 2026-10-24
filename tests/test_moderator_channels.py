"""Тесты: несколько каналов у модератора и точечные проверки прав на канал."""
import asyncio
from unittest.mock import AsyncMock

import handlers.moderator as mod
from keyboards import kb_moderator_channels, kb_moderator_menu
from utils import fsm

CHANNELS = [
    {"channel_id": 10, "title": "Барахолка Москва", "city": "Москва", "is_paused": False},
    {"channel_id": 20, "title": "Барахолка Питер", "city": "Санкт-Петербург", "is_paused": True},
]


def _run(coro):
    return asyncio.run(coro)


def _mock_models(monkeypatch, channels, owned=None):
    """Подменяет доступ к БД: список каналов модератора и проверку владения."""
    monkeypatch.setattr(mod, "get_moderator_channels", lambda uid: list(channels))
    owned_ids = {int(c["channel_id"]) for c in (owned if owned is not None else channels)}
    monkeypatch.setattr(
        mod, "is_moderator_of",
        lambda uid, cid: _as_int(cid) in owned_ids,
    )
    # этими тестами проверяется выбор канала, а не роль владельца
    monkeypatch.setattr(mod, "is_channel_owner", lambda uid, cid: False)
    monkeypatch.setattr(
        mod, "get_channel",
        lambda cid: next((dict(c) for c in channels if int(c["channel_id"]) == _as_int(cid)), None),
    )


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _payloads(kb) -> set:
    """Payload кнопок; у кнопок-ссылок payload нет — берём url."""
    return {
        btn.get("payload") or btn.get("url")
        for row in kb["payload"]["buttons"] for btn in row
    }


# ==================== Проверка владения каналом ====================

def test_owns_checks_database(monkeypatch):
    _mock_models(monkeypatch, CHANNELS, owned=[CHANNELS[0]])
    assert mod._owns(1, 10) is True
    assert mod._owns(1, 20) is False
    assert mod._owns(1, None) is False
    assert mod._owns(1, "мусор") is False


def test_resolve_channel_prefers_fsm_choice(monkeypatch):
    _mock_models(monkeypatch, CHANNELS)
    assert mod._resolve_channel(1, {"mod_channel_id": 20}) == 20
    assert mod._resolve_channel(1, {"mod_channel_id": "20"}) == 20


def test_resolve_channel_single_channel_without_choice(monkeypatch):
    _mock_models(monkeypatch, [CHANNELS[0]])
    assert mod._resolve_channel(1, {}) == 10


def test_resolve_channel_needs_choice_when_several(monkeypatch):
    _mock_models(monkeypatch, CHANNELS)
    assert mod._resolve_channel(1, {}) is None


def test_resolve_channel_ignores_foreign_choice(monkeypatch):
    """Выбранный в FSM канал мог быть отозван — тогда его использовать нельзя."""
    _mock_models(monkeypatch, CHANNELS, owned=[CHANNELS[0]])
    assert mod._resolve_channel(1, {"mod_channel_id": 20}) is None


# ==================== Клавиатуры ====================

def test_channel_picker_lists_all_channels_and_marks_paused():
    kb = kb_moderator_channels(CHANNELS)
    payloads = _payloads(kb)
    assert {"mod_ch:10", "mod_ch:20", "mod_menu"} <= payloads
    labels = [btn["text"] for row in kb["payload"]["buttons"] for btn in row]
    assert any("Москва" in t for t in labels)
    assert any(t.startswith("⏸") for t in labels)


def test_moderator_menu_shows_switch_only_with_several_channels():
    assert "mod_switch" not in _payloads(kb_moderator_menu())
    assert "mod_switch" in _payloads(kb_moderator_menu(has_multiple_channels=True))


def test_panel_text_marks_active_channel():
    text = mod._panel_text(CHANNELS, 20)
    assert "▶️ Барахолка Питер" in text
    assert "▫️ Барахолка Москва" in text
    assert "на паузе" in text


# ==================== Обработка callback ====================

def test_switch_shows_picker(monkeypatch, fake_redis):
    _mock_models(monkeypatch, CHANNELS)
    api = AsyncMock()
    fsm.clear(1)
    _run(mod.on_callback({"payload": "mod_switch", "user": {"user_id": 1}}, api))
    api.update_message.assert_not_awaited()          # сообщения бота ещё нет
    api.send_message.assert_awaited_once()          # отправлен новый экран
    text = api.send_message.await_args.kwargs["text"]
    assert "Выбери канал" in text


def test_open_with_several_channels_asks_to_choose(monkeypatch, fake_redis):
    _mock_models(monkeypatch, CHANNELS)
    api = AsyncMock()
    fsm.clear(2)
    _run(mod.on_callback({"payload": "mod_open", "user": {"user_id": 2}}, api))
    assert "Выбери канал" in api.send_message.await_args.kwargs["text"]


def test_channel_selection_is_stored_and_panel_shown(monkeypatch, fake_redis):
    _mock_models(monkeypatch, CHANNELS)
    api = AsyncMock()
    fsm.clear(3)
    _run(mod.on_callback({"payload": "mod_ch:20", "user": {"user_id": 3}}, api))
    assert fsm.get_state(3)[1]["mod_channel_id"] == 20
    text = api.send_message.await_args.kwargs["text"]
    assert "Панель модератора" in text and "Барахолка Питер" in text


def test_foreign_channel_choice_is_rejected(monkeypatch, fake_redis):
    """Чужой channel_id в кнопке не должен ничего переключать."""
    _mock_models(monkeypatch, CHANNELS, owned=[CHANNELS[0]])
    api = AsyncMock()
    fsm.clear(4)
    _run(mod.on_callback({"payload": "mod_ch:20", "user": {"user_id": 4}}, api))
    assert "mod_channel_id" not in fsm.get_state(4)[1]
    assert "не принадлежит" in api.send_message.await_args.kwargs["text"]


def test_moderation_requires_channel_selection(monkeypatch, fake_redis):
    """Без выбранного канала очередь не открывается — сначала выбор канала."""
    _mock_models(monkeypatch, CHANNELS)
    called = []
    monkeypatch.setattr(mod, "get_listings_for_moderation",
                        lambda cid, limit=1: called.append(cid) or [])
    api = AsyncMock()
    fsm.clear(5)
    _run(mod.on_callback({"payload": "modq_open", "user": {"user_id": 5}}, api))
    assert called == []
    assert "Выбери канал" in api.send_message.await_args.kwargs["text"]


def test_moderation_uses_selected_channel(monkeypatch, fake_redis):
    _mock_models(monkeypatch, CHANNELS)
    called = []
    monkeypatch.setattr(mod, "get_listings_for_moderation",
                        lambda cid, limit=1: called.append(cid) or [])
    api = AsyncMock()
    fsm.clear(6)
    fsm.update_data(6, mod_channel_id=20)
    _run(mod.on_callback({"payload": "modq_open", "user": {"user_id": 6}}, api))
    assert called == [20]


def test_approve_does_nothing_without_owned_channel(monkeypatch, fake_redis):
    """Кнопка «Одобрить» при отозванном канале не публикует пост."""
    _mock_models(monkeypatch, CHANNELS, owned=[CHANNELS[0]])
    publish = AsyncMock()
    api = AsyncMock()
    api.send_message = publish
    fsm.clear(7)
    fsm.update_data(7, mod_channel_id=20, current_listing_id=555, current_channel_id=20)
    _run(mod.on_callback({"payload": "mod_approve", "user": {"user_id": 7}}, api))
    for call in publish.await_args_list:
        assert call.kwargs.get("chat_id") is None


def test_reject_reason_denied_for_foreign_channel(monkeypatch, fake_redis):
    _mock_models(monkeypatch, CHANNELS, owned=[CHANNELS[0]])
    rejected = []
    monkeypatch.setattr(mod, "reject_listing_in_channel",
                        lambda *a, **k: rejected.append(a))
    api = AsyncMock()
    fsm.clear(8)
    fsm.set_state(8, mod.S.MOD_REJECT_REASON)
    fsm.update_data(8, current_listing_id=1, current_channel_id=20)
    _run(mod.on_message({"sender": {"user_id": 8}, "body": {"text": "спам и обман"}}, api))
    assert rejected == []
    assert fsm.get_state(8)[0] == mod.S.IDLE
