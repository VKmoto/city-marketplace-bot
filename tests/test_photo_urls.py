"""Свежие ссылки на фото для мини-приложения.

MAX предупреждает: ссылка на изображение живёт ограниченное время. Поэтому в базе
хранится только токен, а ссылку сервер спрашивает у MAX перед показом каталога.
Здесь проверяем именно этот путь: без него в мини-приложении вместо фото заглушка.
"""
import asyncio

import handlers.miniapp_api as miniapp_api


class _FakeApi:
    def __init__(self, messages, fail: bool = False):
        self.messages = messages
        self.fail = fail
        self.calls = []

    async def get_messages(self, message_ids):
        self.calls.append(sorted(str(mid) for mid in message_ids))
        if self.fail:
            raise RuntimeError("MAX недоступен")
        return self.messages


def _run(coro):
    return asyncio.run(coro)


def _patch(monkeypatch, photos, mids):
    monkeypatch.setattr(miniapp_api, "get_listing_photos", lambda lid: photos.get(lid, []))
    monkeypatch.setattr(miniapp_api, "get_listing_mids", lambda ids: mids)
    monkeypatch.setattr(miniapp_api, "_photo_url_cache", {})


def _message(mid: str, token: str, url: str) -> dict:
    return {
        "message": {
            "body": {
                "mid": mid,
                "attachments": [
                    {"type": "image", "payload": {"token": token, "url": url}},
                ],
            }
        }
    }


def test_resolves_photos_from_messages(monkeypatch):
    _patch(
        monkeypatch,
        {5: [{"token": "t-5"}]},
        {5: ["mid-5"]},
    )
    api = _FakeApi([_message("mid-5", "t-5", "https://i.oneme.ru/i?r=fresh")])

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: ["https://i.oneme.ru/i?r=fresh"]}
    assert api.calls == [["mid-5"]], "за ссылкой идём в MAX, а не в базу"


def test_second_call_uses_cache(monkeypatch):
    _patch(monkeypatch, {5: [{"token": "t-cache"}]}, {5: ["mid-5"]})
    api = _FakeApi([_message("mid-5", "t-cache", "https://i.oneme.ru/i?r=cache")])

    _run(miniapp_api._fresh_photo_urls(api, [5]))
    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: ["https://i.oneme.ru/i?r=cache"]}
    assert len(api.calls) == 1, "ссылку не запрашиваем повторно в пределах TTL"


def test_missing_photo_means_placeholder(monkeypatch):
    _patch(monkeypatch, {5: [{"token": "t-unknown"}]}, {5: ["mid-5"]})
    api = _FakeApi([_message("mid-5", "t-other", "https://i.oneme.ru/i?r=x")])

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: [""]}, "нет ссылки — фронт покажет заглушку"


def test_listing_without_posts_has_no_urls(monkeypatch):
    _patch(monkeypatch, {7: [{"token": "t-7"}]}, {})
    api = _FakeApi([])

    urls = _run(miniapp_api._fresh_photo_urls(api, [7]))

    assert urls == {7: [""]}
    assert api.calls == [], "незачем спрашивать MAX про неопубликованное объявление"


def test_max_failure_does_not_break_catalogue(monkeypatch):
    _patch(monkeypatch, {5: [{"token": "t-5"}]}, {5: ["mid-5"]})
    api = _FakeApi([], fail=True)

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: [""]}, "сбой MAX не должен ронять каталог"


def test_no_api_means_no_lookups(monkeypatch):
    _patch(monkeypatch, {5: [{"token": "t-5"}]}, {5: ["mid-5"]})

    assert _run(miniapp_api._fresh_photo_urls(None, [5])) == {}
