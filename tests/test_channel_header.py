"""Шапка канала: кнопки ведут в бота, а не присылают колбэк."""
import asyncio
from unittest.mock import AsyncMock

from keyboards import kb_channel_card, kb_channel_header


def _buttons(kb):
    return kb["payload"]["buttons"]


# ==================== Клавиатура шапки ====================

def test_header_buttons_are_links_to_bot():
    kb = kb_channel_header("https://max.ru/se13998976_bot")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "link"
    assert buttons[0][0]["url"] == "https://max.ru/se13998976_bot"
    assert buttons[1][0]["url"] == "https://max.ru/se13998976_bot"


def test_header_falls_back_to_callbacks_without_link():
    kb = kb_channel_header("")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "callback"
    assert buttons[0][0]["payload"] == "seller_start"


# ==================== Карточка канала ====================

def test_channel_card_buttons():
    payloads = [b["payload"] for row in _buttons(kb_channel_card(7, False)) for b in row]
    assert payloads == [
        "admin_ch_toggle:7",
        "admin_ch_ren:7",
        "admin_ch_owner:7",
        "admin_ch_del:7",
        "admin_channels",
    ]


def test_channel_card_has_no_diagnostic_buttons():
    """«Обновить шапку» и «Тест кнопок» больше не нужны."""
    labels = [b["text"] for row in _buttons(kb_channel_card(7, False)) for b in row]
    assert not any("Обновить шапку" in t for t in labels)
    assert not any("Тест кнопок" in t for t in labels)


# ==================== Тип канала и ссылка ====================

def _card_text(monkeypatch, channel: dict) -> str:
    """Текст карточки канала без живого MAX."""
    import handlers.admin as admin

    sent = {}

    async def fake_edit(msg_id, api, text, kb=None):
        sent["text"] = text

    monkeypatch.setattr(admin, "edit", fake_edit)
    monkeypatch.setattr(admin, "get_channel", lambda cid: channel)
    monkeypatch.setattr(admin, "get_user", lambda uid: {})

    asyncio.run(admin._render_channel_card(1, AsyncMock(), "m-1", -100))
    return sent["text"]


def _channel(**overrides) -> dict:
    base = {
        "channel_id": -100, "title": "Барахолка", "city": "Геленджик",
        "is_paused": False, "is_active": True, "is_public": True,
        "link": "https://max.ru/channel_gorod",
    }
    base.update(overrides)
    return base


def test_channel_card_marks_public_channel(monkeypatch):
    text = _card_text(monkeypatch, _channel())

    assert "Публичный" in text
    assert "Ссылка канала не получена" not in text


def test_channel_card_explains_private_channel(monkeypatch):
    """Приватный канал: ссылка — приглашение, и об этом надо сказать прямо."""
    text = _card_text(monkeypatch, _channel(is_public=False))

    assert "Приватный" in text
    assert "по ссылке-приглашению" in text


def test_channel_card_warns_without_link(monkeypatch):
    """Без ссылки кнопка «Вернуться в канал» не появится — предупреждаем заранее."""
    text = _card_text(monkeypatch, _channel(link=""))

    assert "Ссылка канала не получена" in text


def test_channel_card_says_when_type_is_unknown(monkeypatch):
    text = _card_text(monkeypatch, _channel(is_public=None))

    assert "не определён" in text


def test_set_channel_link_stores_visibility(monkeypatch):
    import models

    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append((sql, params))

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    models.set_channel_link(-100, "https://max.ru/invite", False)

    sql, params = executed[0]
    assert "is_public = COALESCE" in sql, "тип не затираем, если его не передали"
    assert params == ("https://max.ru/invite", False, -100)


def test_set_channel_link_keeps_type_when_link_missing(monkeypatch):
    """Ссылку не получили, но тип узнали — сохраняем хотя бы тип."""
    import models

    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append((sql, params))

    class Ctx:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    models.set_channel_link(-100, "", False)

    sql, params = executed[0]
    assert "SET is_public" in sql
    assert params == (False, -100)


def test_startup_refreshes_channel_link_every_time(monkeypatch):
    """Ссылку спрашиваем при каждом старте: у приватного канала она меняется."""
    import bot as bot_module
    import models

    calls = []
    monkeypatch.setattr(models, "get_all_channels_for_admin", lambda: [
        {"channel_id": -100, "title": "Городок", "city": "Геленджик"},
    ])
    monkeypatch.setattr(
        models, "set_channel_link",
        lambda cid, link, is_public=None: calls.append((cid, link, is_public)),
    )
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    api.get_chat.return_value = {"link": "https://max.ru/invite_new", "is_public": False}
    api.get_pinned_message.return_value = {
        "message": {"body": {"mid": "m-1", "text": "Добро пожаловать в барахолку"}},
    }
    api.update_message.return_value = True

    asyncio.run(bot_module._backfill_channel_links(api))

    assert calls == [(-100, "https://max.ru/invite_new", False)], (
        "ссылка обновляется даже если прежняя сохранена"
    )
    assert api.update_message.await_args.args[0] == "m-1"
