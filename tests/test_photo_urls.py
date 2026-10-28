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
    monkeypatch.setattr(miniapp_api, "_listing_photo_cache", {})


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


def test_unknown_token_falls_back_to_attachment_order(monkeypatch):
    """Токен в базе мог не сохраниться — тогда берём ссылку по порядку вложений."""
    _patch(monkeypatch, {5: [{"token": "t-unknown"}]}, {5: ["mid-5"]})
    api = _FakeApi([_message("mid-5", "t-other", "https://i.oneme.ru/i?r=x")])

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: ["https://i.oneme.ru/i?r=x"]}


def test_photo_without_token_resolves_by_order(monkeypatch):
    """У фото, присланных пользователем, иногда остаётся только ссылка."""
    _patch(monkeypatch, {5: [{"url": "https://fu.oneme.ru/upload.do"}], }, {5: ["mid-5"]})
    api = _FakeApi([
        {"message": {"body": {"mid": "mid-5", "attachments": [
            {"type": "image", "payload": {"token": "t-5", "url": "https://i.oneme.ru/i?r=one"}},
            {"type": "image", "payload": {"token": "t-6", "url": "https://i.oneme.ru/i?r=two"}},
        ]}}},
    ])

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: ["https://i.oneme.ru/i?r=one"]}


def test_photos_without_any_links_keep_placeholder(monkeypatch):
    _patch(monkeypatch, {5: [{"token": "t-unknown"}]}, {5: ["mid-5"]})
    api = _FakeApi([{"message": {"body": {"mid": "mid-5", "attachments": [
        {"type": "inline_keyboard", "payload": {"buttons": []}},
    ]}}}])

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: [""]}, "нет ссылки — фронт покажет заглушку"


def test_listing_without_posts_has_no_urls(monkeypatch):
    _patch(monkeypatch, {7: [{"token": "t-7"}]}, {})
    api = _FakeApi([])

    urls = _run(miniapp_api._fresh_photo_urls(api, [7]))

    assert urls == {7: [""]}
    assert api.calls == [], "незачем спрашивать MAX про неопубликованное объявление"


def test_empty_result_is_not_cached(monkeypatch):
    """Пока объявление на модерации, поста нет. Пустоту запоминать нельзя.

    Иначе после одобрения мини-приложение ещё десять минут показывало бы заглушку.
    """
    _patch(monkeypatch, {7: [{"token": "t-7"}]}, {})

    _run(miniapp_api._fresh_photo_urls(_FakeApi([]), [7]))

    monkeypatch.setattr(miniapp_api, "get_listing_mids", lambda ids: {7: ["mid-7"]})
    api = _FakeApi([_message("mid-7", "t-7", "https://i.oneme.ru/i?r=after")])
    urls = _run(miniapp_api._fresh_photo_urls(api, [7]))

    assert urls == {7: ["https://i.oneme.ru/i?r=after"]}
    assert api.calls == [["mid-7"]], "после публикации спрашиваем MAX снова"


def test_deeply_nested_url_is_found(monkeypatch):
    """У загруженных фото MAX раскладывает ссылку в неожиданной вложенности."""
    _patch(monkeypatch, {5: [{"token": "t-5"}]}, {5: ["mid-5"]})
    api = _FakeApi([{"message": {"body": {"mid": "mid-5", "attachments": [
        {"type": "image", "payload": {
            "token": "t-5",
            "photo": {"files": [{"url": "https://i.oneme.ru/i?r=nested"}]},
        }},
    ]}}}])

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: ["https://i.oneme.ru/i?r=nested"]}


def test_max_failure_does_not_break_catalogue(monkeypatch):
    _patch(monkeypatch, {5: [{"token": "t-5"}]}, {5: ["mid-5"]})
    api = _FakeApi([], fail=True)

    urls = _run(miniapp_api._fresh_photo_urls(api, [5]))

    assert urls == {5: [""]}, "сбой MAX не должен ронять каталог"


def test_no_api_means_no_lookups(monkeypatch):
    _patch(monkeypatch, {5: [{"token": "t-5"}]}, {5: ["mid-5"]})

    assert _run(miniapp_api._fresh_photo_urls(None, [5])) == {}


def test_body_style_message_resolves_by_order(monkeypatch):
    """GET /messages может вернуть тело сообщения без обёртки message.body.

    Именно на этом ломался разбор: mid и вложения лежат прямо в элементе, ссылки
    находятся, а привязать их к объявлению было нечем.
    """
    _patch(monkeypatch, {16: [{"token": "db-token-1"}, {"token": "db-token-2"}]}, {16: ["mid-16"]})
    api = _FakeApi([
        {
            "mid": "mid-16",
            "attachments": [
                {"type": "image", "payload": {"token": "other-1", "url": "https://i.oneme.ru/i?r=a"}},
                {"type": "image", "payload": {"token": "other-2", "url": "https://i.oneme.ru/i?r=b"}},
                {"type": "inline_keyboard", "payload": {"buttons": []}},
            ],
        },
    ])

    urls = _run(miniapp_api._fresh_photo_urls(api, [16]))

    assert urls == {16: ["https://i.oneme.ru/i?r=a", "https://i.oneme.ru/i?r=b"]}


def test_wrapped_style_message_resolves_by_token(monkeypatch):
    """Другая возможная обёртка: message.body — токен должен совпасть."""
    _patch(monkeypatch, {16: [{"token": "same-token"}]}, {16: ["mid-16"]})
    api = _FakeApi([
        {"message": {"body": {
            "mid": "mid-16",
            "attachments": [
                {"type": "image", "payload": {"token": "same-token", "url": "https://i.oneme.ru/i?r=w"}},
            ],
        }}},
    ])

    urls = _run(miniapp_api._fresh_photo_urls(api, [16]))

    assert urls == {16: ["https://i.oneme.ru/i?r=w"]}
