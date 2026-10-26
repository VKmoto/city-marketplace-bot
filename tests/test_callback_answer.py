"""`POST /answers`: MAX не принимает «пустое» подтверждение нажатия.

Живой лог показал два шага: сначала `400 proto.payload: Empty request body`
(запрос без тела), потом `400 proto.payload: message or notification required`
(тело `{}`). То есть платформа требует в ответе либо новое сообщение, либо
всплывающее уведомление — «просто отпустить кнопку» нельзя.
Поэтому бот больше не подтверждает нажатия: свой экран он присылает обычной правкой
сообщения, а метод `answer_callback` остаётся только для осмысленных ответов.
"""
import asyncio

import max_api


def _run(coro):
    return asyncio.run(coro)


class _Capture:
    def __init__(self):
        self.calls = []

    async def __call__(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        return {"success": True}


def test_answer_with_text_sends_message(monkeypatch):
    api = max_api.MaxAPI("token")
    capture = _Capture()
    monkeypatch.setattr(api, "_request", capture)

    ok = _run(api.answer_callback("cb-1", text="Готово"))

    assert ok is True
    method, path, kwargs = capture.calls[0]
    assert (method, path) == ("POST", "/answers")
    assert kwargs["params"] == {"callback_id": "cb-1"}
    assert kwargs["json"] == {"message": {"text": "Готово"}}


def test_answer_with_keyboard_attaches_it(monkeypatch):
    from keyboards import kb_back

    api = max_api.MaxAPI("token")
    capture = _Capture()
    monkeypatch.setattr(api, "_request", capture)

    _run(api.answer_callback("cb-2", text="Экран", keyboard=kb_back()))

    body = capture.calls[0][2]["json"]
    assert body["message"]["attachments"][0]["type"] == "inline_keyboard"


def test_answer_with_notification(monkeypatch):
    """Тост — это `notification`; «пустой» ответ MAX отвергает."""
    api = max_api.MaxAPI("token")
    capture = _Capture()
    monkeypatch.setattr(api, "_request", capture)

    assert _run(api.answer_callback("cb-3", notification="Готово")) is True
    assert capture.calls[0][2]["json"] == {"notification": "Готово"}


def test_answer_without_text_or_notification_does_nothing(monkeypatch):
    """Подтверждать «вхолостую» нельзя: запрос не отправляется вовсе."""
    api = max_api.MaxAPI("token")
    capture = _Capture()
    monkeypatch.setattr(api, "_request", capture)

    assert _run(api.answer_callback("cb-4")) is False
    assert capture.calls == []


def test_answer_without_callback_id_does_nothing(monkeypatch):
    api = max_api.MaxAPI("token")
    capture = _Capture()
    monkeypatch.setattr(api, "_request", capture)

    assert _run(api.answer_callback("")) is False
    assert capture.calls == []
