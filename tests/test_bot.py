"""Тесты извлечения user_id из webhook-апдейтов."""
from bot import _extract_user_id


def test_callback_user_id():
    update = {"callback": {"user": {"user_id": 42}}}
    assert _extract_user_id(update) == 42


def test_message_sender_id():
    update = {"message": {"sender": {"user_id": 77}}}
    assert _extract_user_id(update) == 77


def test_missing_returns_none():
    assert _extract_user_id({}) is None
    assert _extract_user_id({"message": {}}) is None


def test_invalid_returns_none():
    assert _extract_user_id({"callback": {"user": {"user_id": "abc"}}}) is None
