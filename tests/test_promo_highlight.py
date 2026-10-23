"""Выделение платного объявления: разметка в посте канала."""
import asyncio
from unittest.mock import AsyncMock

from max_api import MaxAPI
from utils.common import listing_post, listing_post_html, listing_post_text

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
    assert html.startswith("🔥 ")
    assert html.count("<mark>") == 1
    assert "📞" in html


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
