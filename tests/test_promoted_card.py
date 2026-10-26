"""Поднятое объявление в «Моих объявлениях»: ярлык сверху и без кнопки «Выделить».

С живого теста: в списке объявление помечено 🔥, но в карточке выглядело обычным,
а кнопка «🔥 Выделить объявление» была доступна, хотя продвижение уже оплачено и идёт.
"""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import handlers.seller as seller
from utils import fsm
from utils.common import promo_until_text

UID = 4242
LISTING = 55


def _run(coro):
    return asyncio.run(coro)


def _labels(kb) -> list[str]:
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


def _env(monkeypatch, *, promoted: bool):
    until = datetime.now() + timedelta(days=2) if promoted else None
    listing = {
        "listing_id": LISTING, "seller_id": UID, "title": "Уборка снега",
        "price": 2500, "description": "Уберу снег", "contact_info": "+79384044419",
        "status": "active", "is_promoted": promoted, "promoted_until": until,
        "category_id": 1, "city": "Геленджик",
    }
    monkeypatch.setattr(seller, "get_listing", lambda lid: listing)
    monkeypatch.setattr(seller, "get_listing_photos", lambda lid: [])
    monkeypatch.setattr(seller, "_pending_placement_payment", lambda lid: None)
    monkeypatch.setattr(seller, "PROMOTION_ENABLED", True)


def _card(monkeypatch, fake_redis, *, promoted: bool):
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")
    _run(seller._render_listing_manage(UID, api, "m-1", LISTING))
    call = api.update_message.await_args
    return call.args[1], call.kwargs["attachments"][0]


def test_promoted_listing_has_badge_on_top(monkeypatch, fake_redis):
    _env(monkeypatch, promoted=True)

    text, _kb = _card(monkeypatch, fake_redis, promoted=True)

    first_line = text.splitlines()[0]
    assert first_line.startswith("🔥 ПОДНЯТО"), first_line
    assert promo_until_text({"promoted_until": datetime.now() + timedelta(days=2)}) in first_line


def test_promoted_listing_has_no_promote_button(monkeypatch, fake_redis):
    """Оплачено — предлагать «Выделить» ещё раз нельзя."""
    _env(monkeypatch, promoted=True)

    _text, kb = _card(monkeypatch, fake_redis, promoted=True)

    labels = _labels(kb)
    assert not any("Выделить" in label for label in labels), labels
    assert any("Редактировать" in label for label in labels)


def test_regular_listing_keeps_promote_button(monkeypatch, fake_redis):
    _env(monkeypatch, promoted=False)

    text, kb = _card(monkeypatch, fake_redis, promoted=False)

    assert "ПОДНЯТО" not in text
    assert any("Выделить" in label for label in _labels(kb))
