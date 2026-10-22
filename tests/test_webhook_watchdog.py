"""Сторож вебхука: состояние подписки видно в логе и восстанавливается само."""
import asyncio
from unittest.mock import AsyncMock

import bot as bot_module

URL = "https://example.com/webhook"


def _api(subs, set_ok=True):
    api = AsyncMock()
    api.get_subscriptions.return_value = subs
    api.set_webhook.return_value = set_ok
    return api


def _ensure(api, url=URL, secret="secret"):
    return asyncio.run(bot_module._ensure_webhook(api, url, secret))


# ==================== Проверка подписки ====================

def test_existing_subscription_needs_no_action():
    api = _api({"subscriptions": [{"url": URL, "update_types": ["message_created"]}]})
    assert _ensure(api) is True
    api.set_webhook.assert_not_awaited()


def test_trailing_slash_is_ignored():
    api = _api({"subscriptions": [{"url": URL + "/"}]})
    assert _ensure(api) is True
    api.set_webhook.assert_not_awaited()


def test_missing_subscription_is_registered():
    """MAX может снять подписку — тогда бот молчит, хотя приложение работает."""
    api = _api({"subscriptions": []})
    assert _ensure(api) is True
    api.set_webhook.assert_awaited_once()
    assert api.set_webhook.await_args.args[0] == URL


def test_subscription_on_another_url_is_replaced():
    api = _api({"subscriptions": [{"url": "https://old.example.com/webhook"}]})
    assert _ensure(api) is True
    api.set_webhook.assert_awaited_once()


def test_read_error_falls_back_to_registration():
    api = _api({"error": "http_500"})
    assert _ensure(api) is True
    api.set_webhook.assert_awaited_once()


def test_failed_registration_is_reported():
    api = _api({"subscriptions": []}, set_ok=False)
    assert _ensure(api) is False


# ==================== Лог состояния ====================

def test_log_state_warns_when_no_subscriptions(caplog):
    api = _api({"subscriptions": []})
    with caplog.at_level("ERROR"):
        asyncio.run(bot_module._log_webhook_state(api))
    assert "НЕТ подписок" in caplog.text


def test_log_state_shows_registered_url(caplog):
    api = _api({"subscriptions": [{"url": URL, "update_types": ["bot_started"]}]})
    with caplog.at_level("INFO"):
        asyncio.run(bot_module._log_webhook_state(api))
    assert URL in caplog.text
    assert "bot_started" in caplog.text


def test_log_state_handles_read_error(caplog):
    api = _api({"error": "http_401"})
    with caplog.at_level("WARNING"):
        asyncio.run(bot_module._log_webhook_state(api))
    assert "http_401" in caplog.text


# ==================== Сброс подписки при старте ====================

def test_reset_removes_old_subscriptions_and_creates_one():
    """Старая подписка с прежним секретом даёт 403 на каждый апдейт — её убираем."""
    api = _api({"subscriptions": [
        {"url": URL},
        {"url": "https://old.example.com/webhook"},
    ]})
    assert asyncio.run(bot_module._reset_webhook(api, URL, "secret")) is True

    deleted = [c.args[0] for c in api.delete_subscription.await_args_list]
    assert URL in deleted and "https://old.example.com/webhook" in deleted
    api.set_webhook.assert_awaited_once()
    assert api.set_webhook.await_args.args[1] == "secret"


def test_reset_works_when_subscriptions_unreadable():
    api = _api({"error": "http_500"})
    assert asyncio.run(bot_module._reset_webhook(api, URL, "secret")) is True
    api.set_webhook.assert_awaited_once()


def test_reset_survives_delete_failure():
    api = _api({"subscriptions": [{"url": "https://old.example.com/webhook"}]})
    api.delete_subscription.side_effect = RuntimeError("boom")
    assert asyncio.run(bot_module._reset_webhook(api, URL, "secret")) is True
    api.set_webhook.assert_awaited_once()


def test_reset_reports_failed_registration():
    api = _api({"subscriptions": []}, set_ok=False)
    assert asyncio.run(bot_module._reset_webhook(api, URL, "secret")) is False
