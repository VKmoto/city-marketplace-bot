"""Ежедневный бэкап базы и границы цены.

Бэкап — это «последняя линия»: если он сломан, узнаётся об этом в самый неудачный
момент. Поэтому проверяем и сборку снимка, и расписание, и отправку файла.
"""
import asyncio
import json
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import max_api
import models
from utils import db_backup, timefmt
from utils.validation import PRICE_MAX, parse_price

UID = 1000000001


def _run(coro):
    return asyncio.run(coro)


class _Cursor:
    def __init__(self, rows_by_table):
        self.rows_by_table = rows_by_table
        self.table = None

    def execute(self, sql, params=None):
        for table, _rows in self.rows_by_table.items():
            if f"FROM {table}" in sql:
                self.table = table
                return

    def fetchone(self):
        return None

    def fetchall(self):
        return self.rows_by_table.get(self.table, [])


class _Ctx:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *exc):
        return False


# ==================== Цена ====================

def test_price_limit_is_almost_a_billion():
    assert PRICE_MAX == 999_999_999.99
    value, error = parse_price("999999999.99")
    assert value == 999_999_999.99 and error is None


def test_price_above_limit_is_rejected():
    for too_big in ("1000000000", "1" + "0" * 12):
        value, error = parse_price(too_big)
        assert value is None and error == "" or value is None, too_big
        assert value is None


def test_price_keeps_two_decimals():
    assert parse_price("2500,5")[0] == 2500.5
    assert parse_price("0,99")[0] == 0.99
    assert parse_price("2500,555")[1], "три знака после запятой — ошибка"


# ==================== Сборка бэкапа ====================

def _fake_db(monkeypatch, rows_by_table):
    cur = _Cursor(rows_by_table)
    monkeypatch.setattr(db_backup, "db_cursor", lambda: _Ctx(cur))
    return cur


def test_backup_contains_all_tables_and_meta(monkeypatch):
    _fake_db(monkeypatch, {
        "listings": [{
            "listing_id": 1, "title": "Уборка снега", "price": Decimal("2500"),
            "created_at": datetime(2026, 10, 24, 12, 0),
        }],
        "users": [{"user_id": UID, "username": "vladimir"}],
    })

    filename, payload, counts = db_backup.build_backup()

    assert filename.startswith("marketplace-backup-") and filename.endswith(".json")
    snapshot = json.loads(payload.decode("utf-8"))
    assert snapshot["meta"]["format"] == "city-marketplace-backup/1"
    assert set(snapshot["tables"]) == set(db_backup.BACKUP_TABLES)
    # Decimal и datetime приводятся к строкам, иначе JSON не соберётся
    listing = snapshot["tables"]["listings"][0]
    assert listing["price"] == "2500"
    assert listing["created_at"].startswith("2026-10-24")
    assert counts["listings"] == 1


def test_backup_survives_broken_table(monkeypatch, caplog):
    """Одна упавшая таблица не должна отменять весь бэкап."""
    class Broken:
        def execute(self, sql, params=None):
            if "FROM listings" in sql:
                raise RuntimeError("relation does not exist")
            if "FROM users" in sql:
                return
            raise RuntimeError("нет таблицы")

        def fetchone(self):
            return None

        def fetchall(self):
            return [{"user_id": 1}] if True else []

    monkeypatch.setattr(db_backup, "db_cursor", lambda: _Ctx(Broken()))

    _filename, payload, counts = db_backup.build_backup()

    assert counts["users"] == 1
    assert counts["listings"] == 0
    assert json.loads(payload.decode("utf-8"))


def test_backup_caption_mentions_file_and_counts():
    caption = db_backup.backup_caption(
        "marketplace-backup-2026-10-24-0200.json", b"x" * 2048,
        {"listings": 12, "users": 30, "channels": 2, "payments": 4},
    )
    assert "Резервная копия базы" in caption
    assert "строк 48" in caption
    assert "listings: 12" in caption


# ==================== Расписание ====================

def test_next_run_is_today_at_two_when_earlier():
    now = timefmt.now().replace(hour=1, minute=0, second=0, microsecond=0)
    wait = db_backup.seconds_until(2, 0, now=now)
    assert 3500 < wait <= 3600


def test_next_run_is_tomorrow_when_already_past():
    now = timefmt.now().replace(hour=3, minute=0, second=0, microsecond=0)
    wait = db_backup.seconds_until(2, 0, now=now)
    assert wait > 20 * 3600, "02:00 уже прошло — ждём следующие сутки"


def test_exact_time_goes_to_next_day():
    now = timefmt.now().replace(hour=2, minute=0, second=0, microsecond=0)
    wait = db_backup.seconds_until(2, 0, now=now)
    assert wait >= 24 * 3600 - 1


# ==================== Отправка файла ====================

def test_send_file_uploads_and_attaches(monkeypatch):
    """Файл уходит в MAX через upload-flow: /uploads → загрузка → /messages.

    В payload — только токен: лишние ключи MAX отвергает
    (`errors.process.attachment.file.not.processed`).
    """
    api = max_api.MaxAPI("token")
    sent = {}

    async def fake_request(method, path, **kwargs):
        sent.setdefault("calls", []).append((method, path))
        if path == "/uploads":
            return {"url": "https://fu.oneme.ru/api/upload.do?x=1"}
        if path == "/messages":
            sent["body"] = kwargs.get("json")
            return {"message": {"body": {"mid": "m-1"}}}
        return {}

    async def fake_upload(meta, filename, content):
        sent["filename"] = filename
        sent["size"] = len(content)
        return "file-token"

    monkeypatch.setattr(api, "_request", fake_request)
    monkeypatch.setattr(api, "_upload_file", fake_upload)

    ok = _run(api.send_file(UID, "backup.json", b'{"a":1}', "подпись"))

    assert ok is True
    assert sent["filename"] == "backup.json" and sent["size"] == 7
    attachment = sent["body"]["attachments"][0]
    assert attachment["type"] == "file"
    assert attachment["payload"] == {"token": "file-token"}
    assert sent["body"]["text"] == "подпись"


def test_upload_token_is_extracted_from_nested_response():
    """Токен бывает и вложенным (photos/files), и в ответе /uploads."""
    assert max_api._extract_upload_token({"token": "t1"}) == "t1"
    assert max_api._extract_upload_token({"photos": {"u": {"token": "t2"}}}) == "t2"
    assert max_api._extract_upload_token({"files": [{"token": "t3"}]}) == "t3"
    assert max_api._extract_upload_token({"ok": True}) is None
    assert max_api._extract_upload_token("текст") is None


def test_attachment_not_ready_is_retried(monkeypatch):
    """Файл ещё готовится в MAX: повторяем с тем же токеном, а не сдаёмся."""
    import max_api as module

    api = max_api.MaxAPI("token")
    message_attempts = []

    async def fake_request(method, path, **kwargs):
        if path == "/uploads":
            return {"url": "https://fu.oneme.ru/api/upload.do?x=1"}
        message_attempts.append(path)
        if len(message_attempts) < 3:
            return {"error": "attachment.not.ready", "code": "attachment.not.ready"}
        return {"message": {"body": {"mid": "m-2"}}}

    async def fake_upload(meta, filename, content):
        return "file-token"

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(api, "_request", fake_request)
    monkeypatch.setattr(api, "_upload_file", fake_upload)
    monkeypatch.setattr(module.asyncio, "sleep", no_sleep)

    ok = _run(api.send_file(UID, "backup.json", b"{}"))

    assert ok is True
    assert len(message_attempts) == 3


def test_send_file_reports_failure(monkeypatch):
    api = max_api.MaxAPI("token")

    async def no_url(method, path, **kwargs):
        return {"error": "http_500"}

    monkeypatch.setattr(api, "_request", no_url)

    assert _run(api.send_file(UID, "backup.json", b"{}")) is False


def test_daily_backup_sends_file_to_admin(monkeypatch):
    import bot as bot_module

    sent = []

    class Api:
        async def send_file(self, user_id, filename, payload, caption=""):
            sent.append((user_id, filename, len(payload), caption))
            return True

    monkeypatch.setattr(bot_module, "ADMIN_USER_ID", UID)
    monkeypatch.setattr(db_backup, "build_backup",
                        lambda: ("backup.json", b'{"tables":{}}', {"listings": 1}))

    ok = _run(bot_module._send_backup(Api()))

    assert ok is True
    assert sent and sent[0][0] == UID and sent[0][1] == "backup.json"


def test_backup_warns_admin_when_upload_fails(monkeypatch):
    import bot as bot_module

    class Api:
        async def send_file(self, *a, **kw):
            return False

    warnings = []

    async def fake_warning(api, uid, text):
        warnings.append(text)

    monkeypatch.setattr(bot_module, "ADMIN_USER_ID", UID)
    monkeypatch.setattr(db_backup, "build_backup", lambda: ("b.json", b"{}", {}))
    monkeypatch.setattr("utils.notify.send_warning", fake_warning)

    ok = _run(bot_module._send_backup(Api()))

    assert ok is False
    assert warnings and "не отправлена" in warnings[0]


def test_backup_is_skipped_without_admin(monkeypatch):
    import bot as bot_module

    monkeypatch.setattr(bot_module, "ADMIN_USER_ID", 0)

    assert _run(bot_module._send_backup(AsyncMock())) is False
