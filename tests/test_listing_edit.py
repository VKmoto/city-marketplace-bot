"""Тесты правки поданного объявления и обновления поста в канале."""
import asyncio
from unittest.mock import AsyncMock

import handlers.seller as seller
from keyboards import kb_listing_edit_fields, kb_listing_manage
from utils import audit, fsm
from utils.fsm import S

LISTING_ID = 5
SELLER_ID = 900


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb) -> set:
    return {btn["payload"] for row in kb["payload"]["buttons"] for btn in row}


def _listing(**kwargs) -> dict:
    base = {
        "listing_id": LISTING_ID, "seller_id": SELLER_ID, "title": "Велосипед",
        "price": 5000, "description": "Почти новый", "contact_info": "@vasya",
        "status": "active",
    }
    base.update(kwargs)
    return base


def _setup(monkeypatch, *, listing=None, targets=None, channels=(10,)):
    # объявление «в БД»: правка меняет его, поэтому пост обновляется новым текстом
    stored = {"listing": dict(listing or _listing())}
    monkeypatch.setattr(seller, "get_listing", lambda lid: dict(stored["listing"]))
    monkeypatch.setattr(seller, "get_listing_photos", lambda lid: [])
    monkeypatch.setattr(seller, "get_listing_post_targets",
                        lambda lid: targets if targets is not None else [{"channel_id": 10, "message_id": "m-post"}])
    monkeypatch.setattr(seller, "get_listing_channel_ids", lambda lid: list(channels))
    updates = []

    def fake_update(lid, field, value):
        updates.append((lid, field, value))
        stored["listing"][field] = value

    monkeypatch.setattr(seller, "update_listing_field", fake_update)
    logged = []
    monkeypatch.setattr(seller, "log_action", lambda *a, **k: logged.append(a))
    staff = []

    async def fake_staff(api, channel_id, text, attachments=None, skip_user_id=None):
        staff.append((channel_id, text))
        return 1

    monkeypatch.setattr(seller.notify, "notify_channel_staff", fake_staff)
    monkeypatch.setattr(seller.notify, "channel_label", lambda cid: f"канал {cid}")
    monkeypatch.setattr(seller.notify, "send_service", AsyncMock(return_value=True))
    monkeypatch.setattr(seller.notify, "send_warning", AsyncMock(return_value=True))
    monkeypatch.setattr(seller, "is_muted", lambda uid, cid=None: False)
    # Правка опубликованного объявления возвращает его в модерацию
    moderation: list[int] = []
    monkeypatch.setattr(seller, "send_listing_to_moderation",
                        lambda lid: moderation.append(lid))
    monkeypatch.setattr(seller, "_hide_channel_posts", AsyncMock())
    return updates, logged, staff


def _message(text: str, user_id: int = SELLER_ID) -> dict:
    return {"sender": {"user_id": user_id}, "body": {"text": text}}


# ==================== Клавиатуры и вход в правку ====================

def test_edit_fields_keyboard():
    payloads = _payloads(kb_listing_edit_fields(LISTING_ID))
    assert {f"editf:title:{LISTING_ID}", f"editf:price:{LISTING_ID}",
            f"editf:description:{LISTING_ID}", f"editf:contact_info:{LISTING_ID}"} <= payloads


def test_manage_keyboard_opens_field_menu():
    """Раньше кнопка «Редактировать» возвращала ту же карточку — это была заглушка."""
    assert f"editf_menu:{LISTING_ID}" in _payloads(kb_listing_manage(LISTING_ID))


def test_field_menu_shows_what_to_edit(monkeypatch, fake_redis):
    _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-1")

    _run(seller.on_callback({"payload": f"editf_menu:{LISTING_ID}",
                             "user": {"user_id": SELLER_ID}}, api))

    assert "Что изменить?" in api.update_message.await_args.args[1]


def test_choosing_field_sets_state(monkeypatch, fake_redis):
    _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-2")

    _run(seller.on_callback({"payload": f"editf:title:{LISTING_ID}",
                             "user": {"user_id": SELLER_ID}}, api))

    state, data, _ = fsm.get_state(SELLER_ID)
    assert state == S.SELLER_EDIT_TITLE
    assert data.get("edit_listing_id") == LISTING_ID
    assert "новое название" in api.update_message.await_args.args[1]


def test_foreign_listing_cannot_be_edited(monkeypatch, fake_redis):
    """Чужое объявление править нельзя — отвечаем плашкой, экран не трогаем."""
    _setup(monkeypatch, listing=_listing(seller_id=12345))
    warned = []

    async def fake_warning(api, uid, text, keyboard=None):
        warned.append(text)
        return True

    monkeypatch.setattr(seller.notify, "send_warning", fake_warning)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-3")

    _run(seller.on_callback({"payload": f"editf:title:{LISTING_ID}",
                             "user": {"user_id": SELLER_ID}}, api))

    assert warned and "не найдено" in warned[0]


# ==================== Применение правки ====================

def test_title_edit_returns_listing_to_moderation(monkeypatch, fake_redis):
    """Правка опубликованного объявления больше не применяется сразу."""
    updates, logged, staff = _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-4")
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_TITLE)
    fsm.update_data(SELLER_ID, edit_listing_id=LISTING_ID)

    _run(seller.on_edit_message(_message("Горный велосипед"), api))

    assert updates == [(LISTING_ID, "title", "Горный велосипед")]
    assert logged and logged[0][1] == audit.ACTION_LISTING_EDIT
    assert staff and staff[0][0] == 10, "модераторов предупредили"
    # пост скрыт до повторного одобрения, статус сброшен
    seller._hide_channel_posts.assert_awaited()
    text = api.update_message.await_args.args[1]
    assert "на повторную проверку" in text
    assert fsm.get_state(SELLER_ID)[0] == S.IDLE


def test_price_can_be_set_free(monkeypatch, fake_redis):
    updates, _, _ = _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-5")
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_PRICE)
    fsm.update_data(SELLER_ID, edit_listing_id=LISTING_ID)

    _run(seller.on_edit_message(_message("бесплатно"), api))

    assert updates == [(LISTING_ID, "price", 0)]


def test_price_accepts_comma(monkeypatch, fake_redis):
    updates, _, _ = _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-6")
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_PRICE)
    fsm.update_data(SELLER_ID, edit_listing_id=LISTING_ID)

    _run(seller.on_edit_message(_message("1 500,50 ₽"), api))

    assert updates == [(LISTING_ID, "price", 1500.5)]


def test_short_title_is_rejected(monkeypatch, fake_redis):
    updates, _, _ = _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-7")
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_TITLE)
    fsm.update_data(SELLER_ID, edit_listing_id=LISTING_ID)

    _run(seller.on_edit_message(_message("ok"), api))

    assert updates == []
    assert "от 3 до 100" in api.update_message.await_args.args[1]
    assert fsm.get_state(SELLER_ID)[0] == S.SELLER_EDIT_TITLE  # остаёмся в правке


def test_too_long_contact_is_rejected(monkeypatch, fake_redis):
    updates, _, _ = _setup(monkeypatch)
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-8")
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_CONTACT)
    fsm.update_data(SELLER_ID, edit_listing_id=LISTING_ID)

    _run(seller.on_edit_message(_message("x" * 300), api))

    assert updates == []
    assert "255" in api.update_message.await_args.args[1]


def test_long_contact_is_rejected_when_creating(monkeypatch, fake_redis):
    """Длинный контакт раньше падал в БД, и продавец не получал ответа."""
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-11")
    fsm.set_state(SELLER_ID, S.SELLER_CONTACT)

    _run(seller.on_message(_message("x" * 300), api))

    assert "255" in api.update_message.await_args.args[1]
    # состояние не изменилось — ждём корректный контакт
    assert fsm.get_state(SELLER_ID)[0] == S.SELLER_CONTACT


def test_valid_contact_passes(monkeypatch, fake_redis):
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-12")
    fsm.set_state(SELLER_ID, S.SELLER_CONTACT)

    _run(seller.on_message(_message("+7 999 000-00-00"), api))

    assert fsm.get_state(SELLER_ID)[0] == S.SELLER_PHOTOS
    assert fsm.get_state(SELLER_ID)[1]["contact_info"] == "+7 999 000-00-00"


def test_failed_post_update_is_reported(monkeypatch, fake_redis):
    """Пост скрыть не удалось — это не должно ломать отправку на модерацию."""
    updates, _, _ = _setup(monkeypatch)
    api = AsyncMock()
    api.update_message.return_value = False
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-9")
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_TITLE)
    fsm.update_data(SELLER_ID, edit_listing_id=LISTING_ID)

    _run(seller.on_edit_message(_message("Горный велосипед"), api))

    assert updates  # правка в БД сохранена
    texts = [c.args[1] for c in api.update_message.await_args_list if len(c.args) > 1]
    assert any("на повторную проверку" in t for t in texts)


def test_edit_without_published_post_stays_active(monkeypatch, fake_redis):
    """Если объявление ещё не опубликовано, повторная модерация не нужна."""
    updates, _, _ = _setup(monkeypatch, targets=[])
    api = AsyncMock()
    fsm.clear(SELLER_ID)
    fsm.set_msg_id(SELLER_ID, "m-10")
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_TITLE)
    fsm.update_data(SELLER_ID, edit_listing_id=LISTING_ID)

    _run(seller.on_edit_message(_message("Горный велосипед"), api))

    assert updates
    text = api.update_message.await_args.args[1]
    assert "Изменения сохранены" in text
    assert "повторную проверку" not in text


# ==================== Маршрутизация ====================

def test_router_sends_edit_states_to_seller(monkeypatch, fake_redis):
    import handlers.router as router
    called = []

    async def fake_on_edit(message, api):
        called.append(message)

    monkeypatch.setattr(seller, "on_edit_message", fake_on_edit)
    fsm.clear(SELLER_ID)
    fsm.set_state(SELLER_ID, S.SELLER_EDIT_TITLE)

    _run(router.handle_message(_message("Новое название"), api=None))

    assert len(called) == 1
