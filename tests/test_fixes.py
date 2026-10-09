"""Тесты исправлений: вход из канала, идемпотентность UI, роли, лимиты клавиатур."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import handlers.router as router
from handlers import buyer
from keyboards import inline_kb, kb_main_menu, kb_moderation, kb_cities_for_buyer, kb_cities_toggle
from keyboards import kb_categories_with_search
from utils import fsm
from utils.common import render
from utils.fsm import S

ROOT = Path(__file__).resolve().parent.parent


def _run(coro):
    return asyncio.run(coro)


# ==================== Состояния FSM ====================

def test_buyer_list_state_exists():
    """S.BUYER_LIST использовался в buyer.py, но отсутствовал в классе S."""
    assert S.BUYER_LIST == "buyer_list"
    assert S.BUYER_LIST != S.IDLE


# ==================== render(): вход из поста канала ====================

def test_render_creates_message_when_mid_missing(fake_redis):
    """Покупатель нажал кнопку в посте канала: сообщения бота в личке ещё нет."""
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    fsm.clear(7)

    new_id = _run(render(7, api, None, "Каталог", inline_kb([[("A", "a")]])))

    assert new_id == "m-1"
    api.send_message.assert_awaited_once()
    api.update_message.assert_not_awaited()
    # mid сохранён, следующий экран отредактирует это же сообщение
    assert fsm.get_state(7)[2] == "m-1"


def test_render_edits_existing_message(fake_redis):
    api = AsyncMock()
    api.update_message.return_value = True

    result = _run(render(7, api, "m-42", "Текст", inline_kb([[("A", "a")]])))

    assert result == "m-42"
    api.update_message.assert_awaited_once()
    api.send_message.assert_not_awaited()


def test_render_sends_new_message_if_mid_is_stale(fake_redis):
    """Сохранённый mid устарел (сообщение удалено) — MAX вернул ошибку."""
    api = AsyncMock()
    api.update_message.return_value = False
    api.send_message.return_value = {"message": {"body": {"mid": "m-2"}}}
    fsm.clear(8)

    result = _run(render(8, api, "m-old", "Текст", inline_kb([[("A", "a")]])))

    assert result == "m-2"
    assert fsm.get_state(8)[2] == "m-2"


def test_contact_screen_works_from_channel_post(fake_redis, monkeypatch):
    """Кнопка «Связаться с продавцом» в посте канала раньше молча ничего не делала."""
    listing = {"listing_id": 5, "title": "Велосипед", "status": "active", "seller_id": 99}
    monkeypatch.setattr(buyer, "get_listing", lambda listing_id: listing)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-3"}}}
    fsm.clear(9)

    _run(buyer._render_contact_screen(9, api, None, 5))

    api.send_message.assert_awaited_once()
    text = api.send_message.await_args.kwargs["text"]
    assert "Велосипед" in text
    assert fsm.get_state(9)[0] == S.BUYER_MSG_TO_SELLER


# ==================== Автоопределение канала ====================

def test_source_chat_id_reads_recipient():
    """У объекта Message MAX нет поля chat — канал лежит в recipient.chat_id."""
    callback = {"message": {"recipient": {"chat_id": "-777"}}}
    assert buyer._extract_source_chat_id(callback) == -777

    from handlers import seller
    assert seller._extract_source_chat_id(callback) == -777


def test_source_chat_id_absent_returns_none():
    assert buyer._extract_source_chat_id({"message": {"body": {}}}) is None
    assert buyer._extract_source_chat_id({}) is None


# ==================== Роли в главном меню ====================

def test_main_menu_has_no_admin_button_for_regular_user():
    payloads = _payloads(kb_main_menu())
    assert "admin_open" not in payloads
    assert "mod_open" not in payloads


def test_main_menu_shows_admin_button():
    assert "admin_open" in _payloads(kb_main_menu(is_admin=True))


def test_main_menu_shows_moderator_button():
    assert "mod_open" in _payloads(kb_main_menu(is_moderator=True))


def _payloads(kb) -> set:
    return {btn["payload"] for row in kb["payload"]["buttons"] for btn in row}


# ==================== Роутинг модерации админа ====================

def test_admin_moderation_payloads_are_prefixed_with_admin():
    """payload-ы админа не должны начинаться с mod_: этот префикс роутер отдаёт модератору."""
    kb = kb_moderation(approve_payload="admin_mod_approve", reject_payload="admin_mod_reject")
    payloads = _payloads(kb)
    assert payloads == {"admin_mod_approve", "admin_mod_reject", "mod_menu"}
    assert all(not p.startswith("mod_") for p in payloads if p != "mod_menu")


def test_admin_mod_approve_routes_to_admin(monkeypatch):
    calls = []

    def fake_import(name, *args, **kwargs):
        mod = MagicMock()
        mod.on_callback = AsyncMock(side_effect=lambda c, a: calls.append((name, c["payload"])))
        return mod

    monkeypatch.setattr(router, "import_module", fake_import)
    _run(router.handle_callback(
        {"payload": "admin_mod_approve", "user": {"user_id": 1}, "message": None}, api=None
    ))
    assert calls and calls[0][0] == "handlers.admin"


def test_mod_approve_still_routes_to_moderator(monkeypatch):
    calls = []

    def fake_import(name, *args, **kwargs):
        mod = MagicMock()
        mod.on_callback = AsyncMock(side_effect=lambda c, a: calls.append((name, c["payload"])))
        return mod

    monkeypatch.setattr(router, "import_module", fake_import)
    _run(router.handle_callback(
        {"payload": "mod_approve", "user": {"user_id": 1}, "message": None}, api=None
    ))
    assert calls and calls[0][0] == "handlers.moderator"


# ==================== Лимиты клавиатур MAX ====================

def _check_limits(kb):
    buttons = kb["payload"]["buttons"]
    assert len(buttons) <= 30, f"рядов: {len(buttons)}"
    for row in buttons:
        assert len(row) <= 7
    assert sum(len(r) for r in buttons) <= 210


def test_buyer_city_keyboard_limits():
    cities = [{"city": f"Город {i}", "channel_id": i} for i in range(120)]
    _check_limits(kb_cities_for_buyer(cities))


def test_seller_cities_toggle_limits():
    cities = [{"city": f"Город {i}", "channel_id": i} for i in range(120)]
    _check_limits(kb_cities_toggle(cities, []))


def test_buyer_categories_keyboard_limits():
    cats = [{"name": f"Категория {i}", "category_id": i, "emoji": None} for i in range(120)]
    _check_limits(kb_categories_with_search(cats, city_id=1))


# ==================== Конфиг: необязательный админ и валидация ====================

def _run_config(env_extra: dict) -> subprocess.CompletedProcess:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "REDIS_URL", "MAX_BOT_TOKEN",
                     "WEBHOOK_SECRET", "WEBHOOK_URL", "ADMIN_USER_ID")
    }
    env.update({
        "MAX_BOT_TOKEN": "t",
        "DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
        "REDIS_URL": "redis://localhost:6379/0",
        "WEBHOOK_SECRET": "test-secret-123",
        "WEBHOOK_URL": "https://example.com",
    })
    env.update(env_extra)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-c", "import config; print('OK', config.ADMIN_USER_ID)"],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def test_admin_user_id_is_optional():
    """ADMIN_USER_ID=0 (как в .env.example) не должен ронять бота на старте."""
    p = _run_config({"ADMIN_USER_ID": "0"})
    assert p.returncode == 0, p.stderr
    assert "OK 0" in p.stdout


def test_admin_user_id_absent_is_fine():
    p = _run_config({})
    assert p.returncode == 0, p.stderr


def test_webhook_secret_with_bad_chars_fails():
    p = _run_config({"WEBHOOK_SECRET": "секрет с пробелами"})
    assert p.returncode != 0
    assert "WEBHOOK_SECRET" in p.stderr


def test_webhook_url_must_be_https():
    p = _run_config({"WEBHOOK_URL": "http://example.com"})
    assert p.returncode != 0
    assert "WEBHOOK_URL" in p.stderr


def test_port_must_be_number():
    p = _run_config({"PORT": "восемьдесят"})
    assert p.returncode != 0
    assert "PORT" in p.stderr


# ==================== Rate limiter ====================

def test_rate_limiter_blocks_after_limit(fake_redis):
    """Регресс: одинаковые метки времени схлопывались в одну запись ZSET."""
    from middlewares.rate_limiter import is_rate_limited

    for _ in range(5):
        assert is_rate_limited(4242, "update", max_requests=5, window_seconds=30) is False
    assert is_rate_limited(4242, "update", max_requests=5, window_seconds=30) is True
