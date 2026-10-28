"""Rate limit без «залипания», и сервисные сообщения, которые сами убираются."""
import asyncio
import time
from unittest.mock import AsyncMock

import bot as bot_module
import handlers.menu as menu
import handlers.router as router
import middlewares.rate_limiter as rate_limiter
import utils.notify as notify
from config import ADMIN_USER_ID
from middlewares.rate_limiter import is_rate_limited
from utils import fsm
from utils.common import edit


def _run(coro):
    return asyncio.run(coro)


def _api(mid="svc-1"):
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": mid}}}
    api.update_message.return_value = True
    api.delete_message.return_value = True
    return api


# ==================== Rate limit не продлевает сам себя ====================

def test_rejected_attempts_do_not_extend_the_window():
    """Раньше каждая отклонённая попытка записывалась и продлевала блокировку."""
    uid = 9001
    window = 0.5
    assert is_rate_limited(uid, "t", max_requests=1, window_seconds=window) is False

    allowed_at = None
    started = time.time()
    for _ in range(8):
        time.sleep(0.1)
        if not is_rate_limited(uid, "t", max_requests=1, window_seconds=window):
            allowed_at = time.time() - started
            break

    assert allowed_at is not None, "окно должно было освободиться"
    assert allowed_at < 1.2, f"блокировка затянулась: {allowed_at:.2f} c"


def test_limit_is_per_user_and_action():
    assert is_rate_limited(9101, "a", max_requests=1, window_seconds=30) is False
    assert is_rate_limited(9101, "a", max_requests=1, window_seconds=30) is True
    assert is_rate_limited(9101, "b", max_requests=1, window_seconds=30) is False
    assert is_rate_limited(9102, "a", max_requests=1, window_seconds=30) is False


# ==================== «Начать» не ограничивается ====================

def test_bot_started_ignores_rate_limit(monkeypatch):
    """Пользователь может нажать «Начать» несколько раз — меню обязано прийти."""
    dispatched = []

    async def fake_dispatch(update, api):
        dispatched.append(update)

    monkeypatch.setattr(bot_module, "dispatch_update", fake_dispatch)
    monkeypatch.setattr(bot_module, "is_rate_limited", lambda *a, **kw: True)

    _run(bot_module.process_update(None, {"bot_started": {"user": {"user_id": 5}}}))

    assert dispatched, "bot_started должен обрабатываться даже при исчерпанном лимите"


def test_callback_still_respects_rate_limit(monkeypatch):
    dispatched = []

    async def fake_dispatch(update, api):
        dispatched.append(update)

    monkeypatch.setattr(bot_module, "dispatch_update", fake_dispatch)
    monkeypatch.setattr(bot_module, "is_rate_limited", lambda *a, **kw: True)

    _run(bot_module.process_update(
        None, {"callback": {"payload": "admin_open", "user": {"user_id": 5}}}
    ))

    assert dispatched == []


# ==================== Сервисные сообщения ====================

def test_service_message_ids_are_remembered_and_popped(fake_redis):
    fsm.clear(ADMIN_USER_ID)
    fsm.add_service_msg(ADMIN_USER_ID, "s1")
    fsm.add_service_msg(ADMIN_USER_ID, "s2")

    assert fsm.pop_service_msgs(ADMIN_USER_ID) == ["s1", "s2"]
    assert fsm.pop_service_msgs(ADMIN_USER_ID) == [], "список очищается после чтения"


def test_send_service_without_keyboard_is_a_plain_notice(fake_redis):
    """Без клавиатуры — обычная эфемерная плашка: кнопки «ОК» больше нет.

    Так устроены информационные сообщения (оплата, телефоны): лишнее нажатие не
    нужно, а если обработчик «ОК» не сработает, плашка останется навсегда.
    """
    fsm.clear(ADMIN_USER_ID)
    api = _api("svc-9")

    assert _run(notify.send_service(api, ADMIN_USER_ID, "Сводка")) is True

    assert "attachments" not in api.send_message.await_args.kwargs, (
        "плашка без кнопок исчезает при следующем действии"
    )
    assert fsm.pop_service_msgs(ADMIN_USER_ID) == ["svc-9"]


def test_send_service_keeps_explicit_buttons(fake_redis):
    """Кнопки передаются только там, где у плашки есть действие."""
    from keyboards import kb_dismiss

    fsm.clear(ADMIN_USER_ID)
    api = _api("svc-10")

    _run(notify.send_service(api, ADMIN_USER_ID, "Сводка", keyboard=kb_dismiss()))

    kb = api.send_message.await_args.kwargs["attachments"][0]
    payloads = [b["payload"] for row in kb["payload"]["buttons"] for b in row]
    assert payloads == ["dismiss"]
    assert fsm.pop_service_msgs(ADMIN_USER_ID) == ["svc-10"]


def test_send_service_reports_failure(fake_redis):
    api = AsyncMock()
    api.send_message.side_effect = RuntimeError("MAX недоступен")

    assert _run(notify.send_service(api, ADMIN_USER_ID, "Сводка")) is False


def test_cleanup_deletes_old_service_messages(fake_redis):
    fsm.clear(ADMIN_USER_ID)
    fsm.add_service_msg(ADMIN_USER_ID, "old-1")
    fsm.add_service_msg(ADMIN_USER_ID, "old-2")
    api = AsyncMock()

    _run(menu.cleanup_service_messages(api, ADMIN_USER_ID))

    deleted = [c.args[0] for c in api.delete_message.await_args_list]
    assert deleted == ["old-1", "old-2"]
    assert fsm.pop_service_msgs(ADMIN_USER_ID) == []


def test_cleanup_never_deletes_the_live_screen(fake_redis):
    """Иначе чат может остаться пустым."""
    fsm.clear(ADMIN_USER_ID)
    fsm.set_msg_id(ADMIN_USER_ID, "live-1")
    fsm.add_service_msg(ADMIN_USER_ID, "live-1")
    fsm.add_service_msg(ADMIN_USER_ID, "toast-1")
    api = AsyncMock()

    _run(menu.cleanup_service_messages(api, ADMIN_USER_ID))

    deleted = [c.args[0] for c in api.delete_message.await_args_list]
    assert deleted == ["toast-1"]


def test_any_button_press_removes_previous_summary(monkeypatch, fake_redis):
    """Предложение владельца: сводки не должны висеть после следующего нажатия."""
    fsm.clear(ADMIN_USER_ID)
    fsm.add_service_msg(ADMIN_USER_ID, "summary-1")
    api = AsyncMock()
    api.update_message.return_value = True
    monkeypatch.setattr(router, "upsert_user", lambda *a, **kw: None)

    async def fake_menu(*a, **kw):
        return None

    import handlers.admin as admin
    monkeypatch.setattr(admin, "on_callback", fake_menu)
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)

    _run(router.handle_callback(
        {"payload": "admin_open", "user": {"user_id": ADMIN_USER_ID}}, api
    ))

    api.delete_message.assert_awaited_once_with("summary-1")


def test_dismiss_removes_all_known_service_messages(fake_redis):
    fsm.clear(ADMIN_USER_ID)
    fsm.add_service_msg(ADMIN_USER_ID, "old-1")
    api = _api()
    api.delete_message.return_value = True

    _run(menu.on_callback(
        {"payload": "dismiss", "user": {"user_id": ADMIN_USER_ID},
         "message": {"body": {"mid": "clicked"}}},
        api,
    ))

    deleted = [c.args[0] for c in api.delete_message.await_args_list]
    assert set(deleted) == {"old-1", "clicked"}


# ==================== Клавиатура не остаётся «от прошлого экрана» ====================

def test_edit_without_keyboard_clears_buttons():
    """MAX сохраняет старую клавиатуру, если не прислать пустой список."""
    api = AsyncMock()
    api.update_message.return_value = True

    _run(edit("m1", api, "⚠️  Пока нет активных городов."))

    assert api.update_message.await_args.kwargs["attachments"] == []
