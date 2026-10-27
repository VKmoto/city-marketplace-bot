"""Превью фото в каталоге мини-приложения.

Раньше в `listing_photos` сохранялся только `{"token": ...}` — для отправки этого
достаточно, но в каталоге мини-приложения показывать нечего, и вместо фото оставалась
серая заглушка. Теперь храним ещё и публичную ссылку, если MAX её отдал.
"""
from utils.common import (
    photo_display_url,
    photo_payload_for_storage,
    photo_token,
    photos_to_attachments,
)

FLAT = {"token": "tok-1", "url": "https://i.oneme.ru/i?r=abc"}
NESTED = {"photos": {"p1": {"token": "tok-2", "url": "https://i.oneme.ru/i?r=nested"}}}
FILES = {"files": [{"token": "tok-3", "url": "https://i.oneme.ru/i?r=files"}]}
TOKEN_ONLY = {"token": "tok-4"}


def test_display_url_flat():
    assert photo_display_url(FLAT) == "https://i.oneme.ru/i?r=abc"


def test_display_url_nested_photos():
    assert photo_display_url(NESTED) == "https://i.oneme.ru/i?r=nested"


def test_display_url_in_files_list():
    assert photo_display_url(FILES) == "https://i.oneme.ru/i?r=files"


def test_display_url_absent():
    assert photo_display_url(TOKEN_ONLY) is None
    assert photo_display_url("tok") is None
    assert photo_display_url(None) is None


def test_storage_keeps_token_and_url():
    stored = photo_payload_for_storage(FLAT)

    assert stored == {"url": "https://i.oneme.ru/i?r=abc", "token": "tok-1"}


def test_storage_keeps_only_token_when_no_url():
    assert photo_payload_for_storage(TOKEN_ONLY) == {"token": "tok-4"}


def test_storage_falls_back_to_raw_payload():
    raw = {"weird": "structure"}
    assert photo_payload_for_storage(raw) == raw


def test_sending_still_uses_token_only():
    """Ссылка не должна попадать в attachments: MAX принимает только token/url."""
    attachments = photos_to_attachments([photo_payload_for_storage(FLAT)])

    assert attachments == [{"type": "image", "payload": {"token": "tok-1"}}]


def test_photo_token_unchanged_for_token_payload():
    assert photo_token(FLAT) == {"token": "tok-1"}
