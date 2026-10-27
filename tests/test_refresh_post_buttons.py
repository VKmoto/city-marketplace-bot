"""Пересборка кнопок в уже опубликованных постах.

Клавиатура — часть сообщения, поэтому после смены набора кнопок («Подать объявление»
вместо «Пожаловаться») старые посты в каналах сохраняют прежние кнопки. Проверяем,
что пересборка действительно переписывает пост и ставит ссылки в мини-приложение.
"""
import asyncio

import handlers.publishing as publishing
from keyboards import kb_listing_post
from utils.common import mini_app_link


def _run(coro):
    return asyncio.run(coro)


def _listing(listing_id: int = 5) -> dict:
    return {
        "listing_id": listing_id, "title": "Велосипед", "price": 1500,
        "description": "Почти новый", "contact_info": "+7 900 000-00-00",
        "city": "Геленджик", "is_promoted": False, "category_id": 11,
    }


class _Api:
    def __init__(self, update_ok: bool = True, photo_url: str = ""):
        self.updated = []
        self.update_ok = update_ok
        self.photo_url = photo_url

    async def get_username(self):
        return "citymarketbot"

    async def update_message(self, message_id, text, attachments=None, format=None):
        return self.update_ok

    async def update_message_result(self, message_id, text, attachments=None, format=None):
        self.updated.append({
            "message_id": message_id, "text": text,
            "attachments": attachments, "format": format,
        })
        if not self.update_ok:
            return {}
        attachments_out = []
        if self.photo_url:
            attachments_out.append({
                "type": "image",
                "payload": {"token": "photo-1", "url": self.photo_url},
            })
        return {"mid": str(message_id), "attachments": attachments_out}


def _patch(monkeypatch, posts):
    monkeypatch.setattr(publishing, "get_listing", lambda lid: _listing(lid))
    monkeypatch.setattr(publishing, "get_listing_photos", lambda lid: [{"token": "photo-1"}])
    import models

    monkeypatch.setattr(models, "get_published_posts", lambda limit=1000: posts)
    return posts


def test_refresh_updates_every_post(monkeypatch):
    posts = [
        {"listing_id": 5, "channel_id": -100, "message_id": "mid-1"},
        {"listing_id": 5, "channel_id": -200, "message_id": "mid-2"},
    ]
    _patch(monkeypatch, posts)
    api = _Api()

    report = _run(publishing.refresh_post_buttons(api, apply=True))

    assert report["total"] == 2
    assert report["updated"] == 2
    assert report["failed"] == 0
    assert [call["message_id"] for call in api.updated] == ["mid-1", "mid-2"]
    keyboard = api.updated[0]["attachments"][-1]
    urls = [b.get("url") for row in keyboard["payload"]["buttons"] for b in row]
    assert "https://max.ru/citymarketbot?startapp=create" in urls
    assert "https://max.ru/citymarketbot?startapp=similar_5" in urls
    assert api.updated[0]["attachments"][0]["type"] == "image", "фото не теряются"


def test_refresh_dry_run_changes_nothing(monkeypatch):
    _patch(monkeypatch, [{"listing_id": 5, "channel_id": -100, "message_id": "mid-1"}])
    api = _Api()

    report = _run(publishing.refresh_post_buttons(api, apply=False))

    assert report["total"] == 1
    assert report["updated"] == 0
    assert api.updated == []


def test_refresh_reports_failures(monkeypatch):
    _patch(monkeypatch, [{"listing_id": 5, "channel_id": -100, "message_id": "mid-1"}])
    api = _Api(update_ok=False)

    report = _run(publishing.refresh_post_buttons(api, apply=True))

    assert report["failed"] == 1
    assert "mid-1" in report["errors"][0]


def test_keyboard_has_no_report_button():
    kb = kb_listing_post({"listing_id": 5}, mini_app_link("bot", "create"),
                         mini_app_link("bot", "similar_5"))
    labels = [b["text"] for row in kb["payload"]["buttons"] for b in row]
    assert not any("Пожаловаться" in label for label in labels)
    assert any("Подать объявление" in label for label in labels)


def test_refresh_saves_photo_urls_from_updated_message(monkeypatch):
    """После правки поста MAX присылает ссылки на фото — ими пользуется каталог."""
    posts = [{"listing_id": 5, "channel_id": -100, "message_id": "mid-1"}]
    _patch(monkeypatch, posts)
    saved = []
    monkeypatch.setattr(
        publishing, "set_listing_photo_urls",
        lambda lid, mapping: saved.append((lid, mapping)),
    )
    api = _Api(photo_url="https://i.oneme.ru/i?r=abc")

    _run(publishing.refresh_post_buttons(api, apply=True))

    assert saved == [(5, {"photo-1": "https://i.oneme.ru/i?r=abc"})]


def test_refresh_keeps_working_without_photo_urls(monkeypatch):
    posts = [{"listing_id": 5, "channel_id": -100, "message_id": "mid-1"}]
    _patch(monkeypatch, posts)
    saved = []
    monkeypatch.setattr(
        publishing, "set_listing_photo_urls",
        lambda lid, mapping: saved.append((lid, mapping)),
    )
    api = _Api(photo_url="")

    report = _run(publishing.refresh_post_buttons(api, apply=True))

    assert report["updated"] == 1
    assert saved == [], "без ссылок в ответе ничего не сохраняем"
