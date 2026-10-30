"""Шапка канала: кнопки ведут в бота, а не присылают колбэк."""
import asyncio
from unittest.mock import AsyncMock

from config import ADMIN_USER_ID
from keyboards import kb_channel_card, kb_channel_header


def _buttons(kb):
    return kb["payload"]["buttons"]


# ==================== Клавиатура шапки ====================

def test_header_buttons_are_links_to_bot():
    kb = kb_channel_header("https://max.ru/se13998976_bot")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "link"
    assert buttons[0][0]["url"] == "https://max.ru/se13998976_bot"
    assert buttons[0][0]["text"] == "📝  Подать объявление"


def test_header_second_button_writes_to_admin():
    """Вторая кнопка шапки — «Написать админу» со ссылкой на профиль в MAX."""
    from config import ADMIN_CONTACT_URL

    buttons = _buttons(kb_channel_header("https://max.ru/se13998976_bot"))
    admin_button = buttons[1][0]

    assert admin_button["type"] == "link"
    assert admin_button["text"] == "✉️  Написать админу"
    assert admin_button["url"] == ADMIN_CONTACT_URL
    assert ADMIN_CONTACT_URL.startswith("https://max.ru/u/")


def test_admin_url_can_be_overridden():
    buttons = _buttons(kb_channel_header("https://max.ru/bot", admin_url="https://max.ru/u/other"))

    assert buttons[1][0]["url"] == "https://max.ru/u/other"


def test_header_falls_back_to_callbacks_without_link():
    kb = kb_channel_header("")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "callback"
    assert buttons[0][0]["payload"] == "seller_start"
    # Даже без ссылки на бота «Написать админу» остаётся рабочей ссылкой
    assert buttons[1][0]["type"] == "link"
    assert buttons[1][0]["url"].startswith("https://max.ru/u/")


# ==================== Карточка канала ====================

def test_channel_card_buttons():
    payloads = [b["payload"] for row in _buttons(kb_channel_card(7, False)) for b in row]
    assert payloads == [
        "admin_ch_toggle:7",
        "admin_ch_ren:7",
        "admin_ch_header:7",
        "admin_ch_owner:7",
        "admin_ch_del:7",
        "admin_channels",
    ]


def test_custom_header_text_with_default_fallback():
    """Текст шапки можно задать свой; пустой — стандартный."""
    import models
    from max_api import MaxAPI

    assert models.channel_header_text({"header_text": "Наш текст"}) == "Наш текст"
    assert models.channel_header_text({"header_text": "   "}) == MaxAPI.CHANNEL_HEADER_TEXT
    assert models.channel_header_text({}) == MaxAPI.CHANNEL_HEADER_TEXT
    assert "запасной путь" in MaxAPI.CHANNEL_HEADER_TEXT, "новый стандартный текст"


def test_admin_sets_custom_header_text(monkeypatch, fake_redis):
    """Админ меняет текст шапки из карточки канала — сообщение правится сразу."""
    import handlers.admin as admin
    from utils import fsm

    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    channel = {
        "channel_id": -100, "city": "Москва", "title": "Объявления Москвы",
        "is_paused": False, "header_mid": "h-1", "header_text": None,
        "owner_user_id": None, "pause_reason": None, "link": "https://max.ru/c",
        "is_public": True,
    }
    monkeypatch.setattr(admin, "get_channel", lambda cid: channel)
    saved = {}

    def save(cid, text):
        saved.update(cid=cid, text=text)
        # как в базе: сохранённый текст сразу виден следующему чтению канала
        channel["header_text"] = text or None

    monkeypatch.setattr(admin, "set_channel_header_text", save)
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    api.update_message.return_value = {"ok": True}
    fsm.clear(ADMIN_USER_ID)
    fsm.set_state(ADMIN_USER_ID, admin.S.ADMIN_CH_HEADER)
    fsm.update_data(ADMIN_USER_ID, channel_id=-100)

    asyncio.run(admin.on_message(
        {"sender": {"user_id": ADMIN_USER_ID}, "body": {"text": "Привет из шапки"}},
        api,
    ))

    assert saved == {"cid": -100, "text": "Привет из шапки"}
    assert api.update_message.await_args.args[0] == "h-1", "правим ту же шапку"
    assert api.update_message.await_args.args[1] == "Привет из шапки"


def test_admin_resets_header_text_with_dash(monkeypatch, fake_redis):
    """«-» возвращает стандартный текст."""
    import handlers.admin as admin
    from utils import fsm

    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_channel", lambda cid: {
        "channel_id": cid, "city": "Москва", "title": "Москва", "is_paused": False,
        "header_mid": "h-1", "header_text": "старый", "owner_user_id": None,
        "pause_reason": None, "link": "", "is_public": True,
    })
    saved = {}
    monkeypatch.setattr(admin, "set_channel_header_text",
                        lambda cid, text: saved.update(text=text))
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    api.update_message.return_value = {"ok": True}
    fsm.clear(ADMIN_USER_ID)
    fsm.set_state(ADMIN_USER_ID, admin.S.ADMIN_CH_HEADER)
    fsm.update_data(ADMIN_USER_ID, channel_id=-100)

    asyncio.run(admin.on_message(
        {"sender": {"user_id": ADMIN_USER_ID}, "body": {"text": "-"}}, api,
    ))

    assert saved == {"text": ""}, "пустой текст = стандартный"


def test_custom_header_is_detected_by_mid_not_by_prefix(monkeypatch):
    """Свой текст не начинается с «Добро пожаловать» — шапку ищем по mid."""
    import bot as bot_module
    import models

    monkeypatch.setattr(models, "get_all_channels_for_admin", lambda: [
        {"channel_id": -100, "title": "Городок", "city": "Москва",
         "header_mid": "h-9", "header_text": "Свой текст шапки"},
    ])
    monkeypatch.setattr(models, "set_channel_link", lambda cid, link, is_public=None: None)
    api = AsyncMock()
    api.get_username.return_value = "se1_bot"
    api.get_chat.return_value = {"link": "https://max.ru/c", "is_public": True,
                                 "title": "Городок"}
    api.get_pinned_message.return_value = {
        "message": {"body": {"mid": "m-1", "text": "Совсем другой текст"}},
    }
    api.update_message.return_value = True

    asyncio.run(bot_module._backfill_channel_links(api))

    assert api.update_message.await_args.args[0] == "h-9"
    assert api.update_message.await_args.args[1] == "Свой текст шапки"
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
