"""replace_screen: «вход заново» всегда даёт видимое сообщение."""
import asyncio
from unittest.mock import AsyncMock

from keyboards import kb_main_menu
from utils import fsm
from utils.common import replace_screen
from utils.fsm import S

UID = 77001


def _api(mid="new-1"):
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": mid}}}
    api.delete_message.return_value = True
    return api


def _run(coro):
    return asyncio.run(coro)


def test_deletes_old_screen_and_sends_new(fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "old-1")

    new_id = _run(replace_screen(UID, api, "Привет", kb_main_menu()))

    api.delete_message.assert_awaited_once_with("old-1")
    api.send_message.assert_awaited_once()
    assert new_id == "new-1"
    assert fsm.get_state(UID)[2] == "new-1"


def test_works_when_old_message_is_gone(fake_redis):
    """После очистки переписки удалять нечего — главное, отправить новое."""
    api = _api("new-2")
    api.delete_message.side_effect = RuntimeError("message not found")
    fsm.clear(UID)
    fsm.set_msg_id(UID, "gone-1")

    new_id = _run(replace_screen(UID, api, "Привет"))

    assert new_id == "new-2"
    assert fsm.get_state(UID)[2] == "new-2"


def test_reset_clears_unfinished_flow(fake_redis):
    api = _api("new-3")
    fsm.clear(UID)
    fsm.set_state(UID, S.SELLER_TITLE, title="черновик")
    fsm.set_msg_id(UID, "old-3")

    _run(replace_screen(UID, api, "Меню", kb_main_menu(), reset=True))

    state, data, msg_id = fsm.get_state(UID)
    assert state == S.IDLE
    assert data.get("title") is None
    assert msg_id == "new-3"


def test_no_old_screen_just_sends(fake_redis):
    api = _api("new-4")
    fsm.clear(UID)

    new_id = _run(replace_screen(UID, api, "Меню"))

    api.delete_message.assert_not_awaited()
    assert new_id == "new-4"


def test_failed_send_keeps_old_screen(fake_redis):
    """Лучше дубликат, чем пустой чат: старый экран удаляем только после отправки."""
    api = _api()
    api.send_message.return_value = {"error": "http_429"}
    fsm.clear(UID)
    fsm.set_msg_id(UID, "old-5")

    new_id = _run(replace_screen(UID, api, "Каталог"))

    assert new_id is None
    api.delete_message.assert_not_awaited(), "старый экран не должен исчезнуть"
    assert fsm.get_state(UID)[2] == "old-5"
