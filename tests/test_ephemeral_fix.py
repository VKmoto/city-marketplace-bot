"""Один живой экран и эфемерные плашки — после живой проверки.

Два бага со скриншотов:
1. плашки («нет привязанных каналов», «объявление одобрено») оставались в чате
   навсегда — id сервисных сообщений лежали в данных FSM и терялись при любом
   сбросе состояния;
2. из главного меню открывалась админ-панель, а меню оставалось: `render` при
   неудачной правке отправлял новое сообщение и не удалял старое.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.menu as menu
import handlers.moderator as moderator
from utils import fsm
from utils.common import render

UID = 555


def _run(coro):
    return asyncio.run(coro)


# ==================== Эфемерные плашки ====================

def test_service_message_ids_survive_fsm_clear(fake_redis):
    """Сброс сценария не должен «терять» плашки: иначе они остаются в чате."""
    fsm.clear(UID)
    fsm.add_service_msg(UID, "plashka-1")

    fsm.clear(UID)  # как «Начать» или отмена сценария

    assert fsm.pop_service_msgs(UID) == ["plashka-1"]


def test_service_ids_survive_state_reset(fake_redis):
    fsm.clear(UID)
    fsm.set_state(UID, fsm.S.SELLER_TITLE)
    fsm.add_service_msg(UID, "plashka-2")

    fsm.set_state(UID, fsm.S.IDLE)

    assert fsm.pop_service_msgs(UID) == ["plashka-2"]


def test_pop_returns_each_message_once(fake_redis):
    fsm.clear(UID)
    fsm.add_service_msg(UID, "a")
    fsm.add_service_msg(UID, "b")

    assert fsm.pop_service_msgs(UID) == ["a", "b"]
    assert fsm.pop_service_msgs(UID) == []


def test_cleanup_deletes_tracked_plashki(fake_redis):
    fsm.clear(UID)
    fsm.set_msg_id(UID, "live-1")
    fsm.add_service_msg(UID, "plashka-3")
    api = AsyncMock()

    _run(menu.cleanup_service_messages(api, UID))

    api.delete_message.assert_awaited_once_with("plashka-3")


def test_cleanup_keeps_live_screen(fake_redis):
    """Живой экран не удаляем: иначе можно остаться с пустым чатом."""
    fsm.clear(UID)
    fsm.set_msg_id(UID, "live-2")
    fsm.add_service_msg(UID, "live-2")
    api = AsyncMock()

    _run(menu.cleanup_service_messages(api, UID))

    api.delete_message.assert_not_awaited()


def test_moderator_without_channels_registers_warning(fake_redis, monkeypatch):
    """Плашка «нет каналов» тоже должна стать эфемерной."""
    from utils import notify

    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-1"}}}
    monkeypatch.setattr(moderator, "get_moderator_channels", lambda uid: [])
    fsm.clear(UID)

    _run(moderator.on_callback({"payload": "mod_open", "user": {"user_id": UID}}, api))

    assert fsm.pop_service_msgs(UID) == ["w-1"]


# ==================== Один живой экран ====================

def test_render_deletes_old_screen_when_edit_fails(fake_redis):
    """Иначе остаются и меню, и панель — ровно как на скриншоте."""
    fsm.clear(UID)
    api = AsyncMock()
    api.update_message.return_value = False  # MAX отказал в правке
    api.send_message.return_value = {"message": {"body": {"mid": "new-1"}}}

    new_id = _run(render(UID, api, "old-1", "👑  Админ-панель"))

    assert new_id == "new-1"
    api.delete_message.assert_awaited_once_with("old-1")
    assert fsm.get_state(UID)[2] == "new-1"


def test_render_keeps_old_screen_when_new_send_fails(fake_redis):
    """Лучше старый экран, чем пустой чат."""
    fsm.clear(UID)
    api = AsyncMock()
    api.update_message.return_value = False
    api.send_message.return_value = {"error": "http_500"}

    assert _run(render(UID, api, "old-2", "текст")) is None
    api.delete_message.assert_not_awaited()


def test_render_does_not_delete_when_edit_succeeds(fake_redis):
    fsm.clear(UID)
    api = AsyncMock()
    api.update_message.return_value = True

    assert _run(render(UID, api, "same-1", "текст")) == "same-1"
    api.delete_message.assert_not_awaited()
