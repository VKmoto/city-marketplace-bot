"""Всплывающие уведомления (тосты) вместо плашек — пилот на трёх ответах.

Тост — это `notification` в `POST /answers`: виден пару секунд, в истории чата не
остаётся. Доступен только как ответ на нажатие кнопки, поэтому пилот сделан там, где
короткий отказ идёт сразу после тапа и перечитывать его незачем.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.seller as seller
from utils import fsm, notify

UID = 707
LISTING = 31


def _run(coro):
    return asyncio.run(coro)


class _Api:
    def __init__(self):
        self.answers = []
        self.messages = []
        self.answer_ok = True

    async def answer_callback(self, callback_id, text=None, keyboard=None, notification=None):
        self.answers.append({"callback_id": callback_id, "notification": notification})
        return self.answer_ok

    async def send_message(self, user_id=None, text="", attachments=None):
        self.messages.append({"user_id": user_id, "text": text})
        return {"message": {"body": {"mid": f"m-{len(self.messages)}"}}}


def _env(monkeypatch, **kwargs):
    monkeypatch.setattr(seller, "get_payment", kwargs.get(
        "payment", lambda pid: {"payment_id": pid, "user_id": UID, "status": "pending"}
    ))
    monkeypatch.setattr(seller, "get_pending_payment_for_listing", lambda lid: None)
    monkeypatch.setattr(seller, "PROMOTION_ENABLED", kwargs.get("promotion", True))
    monkeypatch.setattr(seller, "_own_listing", kwargs.get("own_listing", lambda uid, lid: {
        "listing_id": lid, "status": "active", "title": "Велосипед",
    }))


# ==================== send_toast ====================

def test_toast_uses_answer_callback(fake_redis):
    api = _Api()

    ok = _run(notify.send_toast(api, "cb-1", "Сохранено"))

    assert ok is True
    assert api.answers == [{"callback_id": "cb-1", "notification": "Сохранено"}]
    assert api.messages == [], "тост не должен дублироваться сообщением"


def test_toast_falls_back_to_plashka_without_callback(fake_redis):
    """Не терять текст: без callback_id остаётся обычная плашка."""
    api = _Api()

    ok = _run(notify.send_toast(api, None, "Сохранено", user_id=UID))

    assert ok is True
    assert api.answers == []
    assert api.messages and api.messages[0]["text"] == "Сохранено"


def test_toast_falls_back_when_max_rejects_it(fake_redis):
    api = _Api()
    api.answer_ok = False

    ok = _run(notify.send_toast(api, "cb-2", "Не найдено", user_id=UID))

    assert ok is True, "плашка отправилась"
    assert api.messages[0]["text"] == "Не найдено"


# ==================== Пилот: три ответа ====================

def test_promo_off_sends_toast(monkeypatch, fake_redis):
    _env(monkeypatch, promotion=False)
    api = _Api()
    fsm.clear(UID)

    _run(seller._render_promo_durations(UID, api, None, LISTING, callback_id="cb-3"))

    assert api.answers == [{"callback_id": "cb-3", "notification": "⬆️ Платное продвижение пока не подключено"}]
    assert api.messages == []


def test_promo_listing_missing_sends_toast(monkeypatch, fake_redis):
    _env(monkeypatch, own_listing=lambda uid, lid: None)
    api = _Api()
    fsm.clear(UID)

    _run(seller._render_promo_durations(UID, api, None, LISTING, callback_id="cb-4"))

    assert api.answers[0]["notification"] == "Объявление не найдено"
    assert api.messages == []


def test_payment_already_processed_sends_toast(monkeypatch, fake_redis):
    _env(monkeypatch, payment=lambda pid: {
        "payment_id": pid, "user_id": UID, "status": "succeeded",
    })
    api = _Api()
    fsm.clear(UID)

    _run(seller._start_payment(UID, api, None, 5, callback_id="cb-5"))

    assert api.answers[0]["notification"] == "Эта заявка уже обработана"
    assert api.messages == []


def test_payment_missing_stays_plashka(monkeypatch, fake_redis):
    """Тут возможен разбор — текст оставляем сообщением, а не тостом."""
    _env(monkeypatch, payment=lambda pid: None)
    api = _Api()
    fsm.clear(UID)

    _run(seller._start_payment(UID, api, None, 5, callback_id="cb-6"))

    assert api.answers == []
    assert "Заявка не найдена" in api.messages[0]["text"]


def test_callback_path_passes_callback_id(monkeypatch, fake_redis):
    """Тост возможен только если id нажатия доходит до места отказа."""
    _env(monkeypatch, promotion=False)
    api = _Api()
    seen = {}

    async def spy(user_id, api_, msg_id, listing_id, callback_id=None):
        seen["callback_id"] = callback_id

    monkeypatch.setattr(seller, "_render_promo_durations", spy)
    monkeypatch.setattr(seller, "_extract_source_chat_id", lambda cb: None)
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(seller.on_callback(
        {"payload": f"promo_menu:{LISTING}", "user": {"user_id": UID},
         "callback_id": "cb-7"}, api
    ))

    assert seen["callback_id"] == "cb-7"
