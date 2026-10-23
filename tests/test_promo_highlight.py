"""Выделение платного объявления: разметка в посте канала и метки в списках."""
import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import handlers.buyer as buyer
from max_api import MaxAPI
from utils.common import (
    fmt_price,
    listing_post,
    listing_post_html,
    listing_post_text,
    promo_status_line,
    promo_until_text,
)

UID = 91001


def _listing(**kwargs):
    base = {"listing_id": 7, "title": "Продам участок", "price": 5000,
            "description": "Хороший участок", "contact_info": "+79384044419"}
    base.update(kwargs)
    return base


def test_promoted_listing_is_highlighted():
    text, fmt = listing_post(_listing(is_promoted=True))
    assert fmt == "html"
    assert "<mark>" in text and "<b>" in text
    assert "🔥" in text


def test_plain_listing_has_no_markup():
    text, fmt = listing_post(_listing(is_promoted=False))
    assert fmt is None
    assert "<mark>" not in text and "<b>" not in text
    assert text == listing_post_text(_listing(is_promoted=False))


def test_user_text_is_escaped():
    """Экранирование обязательно: иначе разметка поедет или сломается пост."""
    html = listing_post_html(_listing(
        title="<script>alert(1)</script>", description="a & b", contact_info="<+7>",
    ))
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "a &amp; b" in html
    assert "&lt;+7&gt;" in html


def test_highlight_keeps_structure():
    html = listing_post_html(_listing(is_promoted=True))
    assert html.startswith("<mark><b><code>────")
    assert "<mark><b>🔥 ПОДНЯТО</b></mark>" in html
    assert html.count("<mark>") == 3, "красные — только ярлык и две линии рамки"
    assert "<h1><b>Продам участок</b></h1>" in html
    assert "📞" in html
    assert html.endswith("</code></b></mark>"), "рамка закрывается после контакта"


def test_frame_is_longer_and_bold():
    """Владелец: линии коротковаты и хочется полужирные."""
    from utils.common import PROMO_RULE, PROMO_RULE_WIDTH

    assert PROMO_RULE_WIDTH == 20
    assert "<mark><b><code>" in PROMO_RULE
    assert PROMO_RULE.count("─") == PROMO_RULE_WIDTH


def test_badge_shows_until_date():
    """Ярлык говорит, до какого числа подъём, а не просто «выделено»."""
    html = listing_post_html(_listing(
        is_promoted=True, promoted_until=datetime(2026, 10, 26, 12, 0)
    ))
    assert "· до 26.10" in html


def test_badge_without_expiry_has_no_date():
    html = listing_post_html(_listing(is_promoted=True, promoted_until=None))
    assert "<mark><b>🔥 ПОДНЯТО</b></mark>\n<h1>" in html
    assert "до " not in html
    assert promo_until_text(_listing()) == ""


def test_badge_and_title_are_bold():
    """Без полужирного ярлык и заголовок выглядят «жидковато» на фоне фото."""
    html = listing_post_html(_listing(is_promoted=True))
    assert "<mark><b>" in html
    assert "<h1><b>" in html


def test_promo_status_line_has_date():
    """Строка для экранов: покупатель и продавец видят, до какого числа подъём."""
    line = promo_status_line(_listing(promoted_until=datetime(2026, 10, 26, 12, 0)))
    assert line == "🔥 Поднято в каталоге до 26.10"
    assert promo_status_line(_listing()) == "🔥 Поднято в каталоге"


def test_price_is_grouped():
    """«2 500 ₽» читается как ценник, «2500 ₽» — нет."""
    assert fmt_price(2500) == "2\u00a0500 ₽"
    assert fmt_price(500) == "500 ₽"
    assert fmt_price(0) == "Бесплатно"


def test_catalog_list_marks_promoted_rows():
    """Платные стоят первыми в списке — огонёк объясняет, почему."""
    kb = buyer._build_list_keyboard(
        [
            _listing(listing_id=1, title="Уборка снега", is_promoted=True),
            _listing(listing_id=2, title="Дрова", is_promoted=False),
        ],
        page=0, total=2,
    )
    labels = [row[0]["text"] for row in kb["payload"]["buttons"]]
    assert labels[0].startswith("🔥 ")
    assert not labels[1].startswith("🔥 ")


def test_startup_refreshes_promoted_posts(monkeypatch):
    """Иначе уже опубликованный платный пост останется со старым оформлением."""
    import bot as bot_module
    import handlers.seller as seller_module

    monkeypatch.setattr("models.get_promoted_listing_ids", lambda: [7, 9])
    refreshed = []

    async def fake_sync(api, listing_id):
        refreshed.append(listing_id)
        return 1

    monkeypatch.setattr(seller_module, "_sync_channel_posts", fake_sync)

    asyncio.run(bot_module._refresh_promoted_posts(AsyncMock()))

    assert refreshed == [7, 9]


def test_send_message_passes_format():
    """format уходит в тело запроса — без него MAX отрисует разметку текстом."""
    api = MaxAPI("token")
    api._request = AsyncMock(return_value={"message": {"body": {"mid": "m-1"}}})
    asyncio.run(api.send_message(chat_id=10, text="<b>x</b>", format="html"))
    assert api._request.await_args.kwargs["json"]["format"] == "html"


def test_update_message_passes_format():
    api = MaxAPI("token")
    api._request = AsyncMock(return_value={"success": True})
    asyncio.run(api.update_message("mid-1", "<b>x</b>", format="html"))
    assert api._request.await_args.kwargs["json"]["format"] == "html"
