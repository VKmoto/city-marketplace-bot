"""Общее правило: эфемерные плашки не вытесняют друг друга и гаснут на действии."""
import asyncio
from unittest.mock import AsyncMock

import handlers.menu as menu
import handlers.router as router
import bot as bot_module
from config import ADMIN_USER_ID
from utils import fsm, notify

UID = 93001


def _run(coro):
    return asyncio.run(coro)


def _api():
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "new-toast"}}}
    api.delete_message.return_value = True
    api.update_message.return_value = True
    return api


def test_new_warning_keeps_the_previous_one(fake_redis):
    """Плашки лежат рядом: новое сообщение больше не съедает предыдущее."""
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "old-toast")

    _run(notify.send_warning(api, UID, "В этом разделе пока нет других объявлений"))

    api.delete_message.assert_not_awaited()
    assert fsm.pop_service_msgs(UID) == ["old-toast", "new-toast"]
    assert api.send_message.await_args.kwargs["text"].startswith("В этом разделе")


def test_service_message_keeps_the_previous_warning(fake_redis):
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "old-toast")

    _run(notify.send_service(api, UID, "Сводка"))

    api.delete_message.assert_not_awaited()
    assert fsm.pop_service_msgs(UID) == ["old-toast", "new-toast"]


def test_payment_notice_is_ephemeral(monkeypatch, fake_redis):
    """«Оплата подтверждена» — плашка, а не вечное сообщение: её уберёт действие."""
    import handlers.admin as admin

    warnings = []

    async def fake_warning(api, uid, text):
        warnings.append((uid, text))
        fsm.add_service_msg(uid, "promo-toast")
        return True

    monkeypatch.setattr(admin.notify, "send_warning", fake_warning)
    monkeypatch.setattr(admin, "get_listing", lambda _id: {"title": "Уборка снега"})

    _run(admin._notify_seller_promotion(
        _api(), {"user_id": UID, "listing_id": 7, "days": 3}, activated=True
    ))

    assert warnings and "Оплата подтверждена" in warnings[0][1]
    api = _api()
    _run(menu.cleanup_service_messages(api, UID))
    api.delete_message.assert_awaited_once_with("promo-toast")


def test_all_plashki_are_removed_by_one_action(fake_redis):
    """Кнопка/сообщение убирает сразу все накопившиеся плашки."""
    api = _api()
    fsm.clear(UID)
    for mid in ("toast-1", "toast-2", "toast-3"):
        fsm.add_service_msg(UID, mid)

    _run(menu.cleanup_service_messages(api, UID))

    deleted = [c.args[0] for c in api.delete_message.await_args_list]
    assert deleted == ["toast-1", "toast-2", "toast-3"]


def test_incoming_message_clears_toasts(monkeypatch, fake_redis):
    """Тост исчезает и от обычного сообщения, а не только от кнопки."""
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "toast-1")
    monkeypatch.setattr(router, "_safe_upsert_user", lambda *a, **kw: None)
    monkeypatch.setattr(router, "module_by_state", lambda state: "menu")
    monkeypatch.setattr(menu, "on_text", AsyncMock(return_value=True))

    _run(router.handle_message({
        "sender": {"user_id": UID}, "body": {"text": "привет"},
    }, api))

    api.delete_message.assert_any_await("toast-1")


def test_screen_reset_purges_toasts(monkeypatch, fake_redis):
    """Сброс экрана (старт, вход по ссылке) не должен оставлять старые плашки."""
    api = _api()
    fsm.clear(UID)
    fsm.add_service_msg(UID, "toast-2")
    monkeypatch.setattr(bot_module, "ADMIN_USER_ID", ADMIN_USER_ID)

    _run(menu.on_bot_started({"user": {"user_id": UID}}, api))

    api.delete_message.assert_any_await("toast-2")
