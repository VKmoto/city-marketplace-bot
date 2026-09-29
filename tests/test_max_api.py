"""Тесты клиента MAX Bot API: авторизация без Bearer, извлечение mid, ретраи, ошибки.

aioresponses несовместим с aiohttp 3.14+ (ClientResponse.__init__ изменился),
поэтому мокируем aiohttp.ClientSession напрямую.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from max_api import MaxAPI
from utils.common import extract_message_id


def _run(coro):
    return asyncio.run(coro)


def _mock_session(status=200, json_data=None, exc=None):
    """Создаёт мок ClientSession: request() возвращает async context manager с resp."""
    session = MagicMock()
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=json_data if json_data is not None else {})

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=None)
    session.request = MagicMock(return_value=cm)
    session.closed = False
    session.close = AsyncMock()
    return session


@pytest.fixture
def api():
    client = MaxAPI("test-token")
    yield client
    asyncio.run(client.close())


def test_auth_header_without_bearer(api):
    """Заголовок Authorization должен быть просто токеном (без 'Bearer ')."""
    captured = {}

    class FakeSession:
        closed = False

        def __init__(self):
            self.close = AsyncMock()

        def request(self, *a, **k):
            raise AssertionError("not used")

    def fake_client_session(*args, **kwargs):
        captured.update(kwargs)
        return FakeSession()

    async def run():
        with patch("max_api.aiohttp.ClientSession", side_effect=fake_client_session):
            await api._get_session()

    asyncio.run(run())
    assert captured["headers"]["Authorization"] == "test-token"


def test_send_message_params(api):
    session = _mock_session(json_data={"message": {"body": {"mid": "x2"}}})
    with patch.object(api, "_get_session", AsyncMock(return_value=session)):
        _run(api.send_message(user_id=42, text="hi"))
    kwargs = session.request.call_args.kwargs
    assert kwargs["params"]["user_id"] == 42
    assert kwargs["json"] == {"text": "hi"}


def test_send_message_chat_id_priority(api):
    session = _mock_session()
    with patch.object(api, "_get_session", AsyncMock(return_value=session)):
        _run(api.send_message(chat_id=7, user_id=42, text="hi"))
    assert "chat_id" in session.request.call_args.kwargs["params"]
    assert "user_id" not in session.request.call_args.kwargs["params"]


def test_extract_message_id_from_body_mid():
    resp = {"message": {"body": {"mid": "abc.123"}, "recipient": {"chat_id": 5}}}
    assert extract_message_id(resp) == "abc.123"


def test_extract_message_id_fallbacks():
    assert extract_message_id({"message": {"mid": "m1"}}) == "m1"
    assert extract_message_id({"mid": "m2"}) == "m2"
    assert extract_message_id({"nothing": 1}) is None
    assert extract_message_id(None) is None


def test_5xx_retried_then_success(api):
    ok_session = _mock_session(status=200, json_data={"success": True})
    fail_session = _mock_session(status=500, json_data={"message": "err"})

    with patch.object(
        api, "_get_session", AsyncMock(side_effect=[fail_session, ok_session])
    ):
        result = _run(api.send_message(user_id=1, text="hi"))
    assert "error" not in result


def test_4xx_no_retry_and_error_key(api):
    session = _mock_session(status=401, json_data={"message": "bad token"})
    with patch.object(api, "_get_session", AsyncMock(return_value=session)):
        result = _run(api.send_message(user_id=1, text="hi"))
    assert result.get("error") == "bad token"
    # Ретрая не было: request вызван ровно один раз
    assert session.request.call_count == 1


def test_4xx_error_message_surfaced(api):
    session = _mock_session(status=403, json_data={"message": "not admin"})
    with patch.object(api, "_get_session", AsyncMock(return_value=session)):
        result = _run(api.send_message(chat_id=5, text="post"))
    assert result.get("error") == "not admin"


def test_update_message_returns_bool(api):
    ok = _mock_session(status=200, json_data={"success": True})
    with patch.object(api, "_get_session", AsyncMock(return_value=ok)):
        assert _run(api.update_message("mid-1", "text")) is True

    bad = _mock_session(status=400, json_data={"message": "nope"})
    with patch.object(api, "_get_session", AsyncMock(return_value=bad)):
        assert _run(api.update_message("mid-2", "text")) is False


def test_delete_message_returns_bool(api):
    ok = _mock_session(status=200, json_data={"success": True})
    with patch.object(api, "_get_session", AsyncMock(return_value=ok)):
        assert _run(api.delete_message("mid-3")) is True


def test_session_created_with_token_header(api):
    """Сессия создаётся с заголовком Authorization без Bearer."""

    class FakeSession:
        closed = False

        def __init__(self):
            self.close = AsyncMock()

        def request(self, *a, **k):
            raise AssertionError("not used")

    captured = {}

    def fake_client_session(*args, **kwargs):
        captured.update(kwargs)
        return FakeSession()

    with patch("max_api.aiohttp.ClientSession", side_effect=fake_client_session):
        _run(api._get_session())

    assert captured["headers"]["Authorization"] == "test-token"
    assert "Bearer" not in captured["headers"]["Authorization"]
