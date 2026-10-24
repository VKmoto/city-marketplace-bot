"""Ответ на callback: MAX требует непустое тело запроса.

Живой лог: на каждое нажатие кнопки `POST /answers` отвечал
`400 {'code': 'proto.payload', 'message': 'Empty request body'}` — потому что запрос
уходил без тела. Подтверждение не работало, кнопки снова «залипали», а лог забивался
ошибками.
"""
import asyncio
from unittest.mock import AsyncMock

import max_api


def _run(coro):
    return asyncio.run(coro)


class _Capture:
    def __init__(self):
        self.calls = []

    async def __call__(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        return {"success": True}


def test_answer_callback_sends_json_body(monkeypatch):
    api = max_api.MaxAPI("token")
    capture = _Capture()
    monkeypatch.setattr(api, "_request", capture)
    monkeypatch.setattr(max_api, "_last_answer_at", 0.0, raising=False)

    ok = _run(api.answer_callback("cb-1"))

    assert ok is True
    method, path, kwargs = capture.calls[0]
    assert (method, path) == ("POST", "/answers")
    assert kwargs.get("params") == {"callback_id": "cb-1"}
    assert kwargs.get("json") == {}, "пустое тело MAX отвергает — нужен хотя бы {}"


def test_answer_callback_respects_rate_limit(monkeypatch):
    api = max_api.MaxAPI("token")
    capture = _Capture()
    monkeypatch.setattr(api, "_request", capture)
    max_api._last_answer_at = 0.0

    _run(api.answer_callback("cb-1"))
    _run(api.answer_callback("cb-2"))

    assert len(capture.calls) == 1, "не чаще двух ответов в секунду"


def test_answer_callback_reports_failure(monkeypatch):
    api = max_api.MaxAPI("token")

    async def failing(method, path, **kwargs):
        return {"error": "http_400"}

    monkeypatch.setattr(api, "_request", failing)
    max_api._last_answer_at = 0.0

    assert _run(api.answer_callback("cb-3")) is False
