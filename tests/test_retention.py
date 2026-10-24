"""Срок хранения снятых объявлений.

Политика (п. 6.5) обещает: после снятия объявления данные хранятся не более
30 дней. Код раньше только помечал строки `status='deleted'` и никогда их не удалял,
то есть база копила всё навсегда. Здесь проверяем чистку.
"""
import asyncio

import models
from config import LISTINGS_RETENTION_DAYS


class Cursor:
    """Курсор-шпион: запоминает SQL и отдаёт заранее заданные строки."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((str(sql), params))

    def fetchall(self):
        return self.replies.pop(0) if self.replies else []

    def fetchone(self):
        return None


class Ctx:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *exc):
        return False


def _spy(monkeypatch, replies):
    cur = Cursor(replies)
    monkeypatch.setattr(models, "db_cursor", lambda: Ctx(cur))
    return cur


def test_retention_default_is_thirty_days():
    assert LISTINGS_RETENTION_DAYS == 30


def test_purge_deletes_old_and_anonymizes_paid(monkeypatch):
    cur = _spy(monkeypatch, [
        [{"listing_id": 7}],   # обезличили: есть платёж
        [{"listing_id": 9}, {"listing_id": 10}],  # удалили
    ])

    result = models.purge_deleted_listings(30)

    assert result == {"deleted": 2, "anonymized": 1}
    sqls = [sql for sql, _ in cur.executed]
    assert any("UPDATE listings" in s and "contact_info = ''" in s for s in sqls)
    assert any("DELETE FROM listings" in s for s in sqls)
    assert any("DELETE FROM listing_photos" in s for s in sqls)
    # Фото удаляем и у обезличенных: на снимках могут быть люди
    photos_sql = next(sql for sql in sqls if "DELETE FROM listing_photos" in sql)
    assert "ANY" in photos_sql


def test_purge_respects_payments_and_retention(monkeypatch):
    """Строки с платежами не удаляем (налоговый учёт) и срок берём из параметра."""
    cur = _spy(monkeypatch, [[], []])

    models.purge_deleted_listings(30)

    anonymize_sql, anonymize_params = cur.executed[0]
    delete_sql, delete_params = cur.executed[1]
    assert "EXISTS (SELECT 1 FROM payments" in anonymize_sql
    assert "NOT EXISTS (SELECT 1 FROM payments" in delete_sql
    assert anonymize_params == (30,)
    assert delete_params == (30,)
    # Возраст считаем от deleted_at, а для старых строк — от created_at
    for sql in (anonymize_sql, delete_sql):
        assert "deleted_at" in sql and "make_interval" in sql


def test_purge_is_quiet_when_nothing_to_do(monkeypatch):
    _spy(monkeypatch, [[], []])

    assert models.purge_deleted_listings(30) == {"deleted": 0, "anonymized": 0}


def test_listing_removal_records_timestamp(monkeypatch):
    """Без deleted_at срок хранения не от чего считать."""
    cur = _spy(monkeypatch, [])

    models.delete_listing(5)

    sql = cur.executed[0][0]
    assert "deleted_at = NOW()" in sql


def test_autodelete_records_timestamp(monkeypatch):
    cur = _spy(monkeypatch, [[]])

    models.autodelete_old_listings()

    sql = cur.executed[0][0]
    assert "deleted_at = NOW()" in sql


def test_maintenance_purges_listings(monkeypatch):
    """Чистка должна быть в ежедневном обслуживании, а не «когда-нибудь»."""
    import bot as bot_module

    calls = []
    monkeypatch.setattr(models, "purge_deleted_listings",
                        lambda days: calls.append(("listings", days)) or
                        {"deleted": 0, "anonymized": 0})
    monkeypatch.setattr(models, "purge_old_payments",
                        lambda days: calls.append(("payments", days)) or 0)
    monkeypatch.setattr(models, "autodelete_old_listings", lambda: 0)
    monkeypatch.setattr(models, "expire_promotions", lambda: [])

    async def fake_warn(_api):
        return 0

    async def stop_after_first_day(_seconds):
        raise SystemExit

    monkeypatch.setattr(bot_module, "_warn_about_expiring", fake_warn)
    monkeypatch.setattr(bot_module.asyncio, "sleep", stop_after_first_day)
    monkeypatch.setattr(bot_module, "MaxAPI", lambda token: type(
        "A", (), {"close": lambda self: asyncio.sleep(0)}
    )())

    try:
        asyncio.run(bot_module._maintenance_loop())
    except SystemExit:
        pass

    assert ("payments", bot_module.PAYMENTS_RETENTION_DAYS) in calls
    assert ("listings", bot_module.LISTINGS_RETENTION_DAYS) in calls
    # Платежи чистим раньше: пока платёж есть, объявление только обезличивается
    assert calls.index(("payments", bot_module.PAYMENTS_RETENTION_DAYS)) < calls.index(
        ("listings", bot_module.LISTINGS_RETENTION_DAYS)
    )


# ==================== Платёжные записи ====================

def test_payments_retention_default_is_sixty_days():
    from config import PAYMENTS_RETENTION_DAYS

    assert PAYMENTS_RETENTION_DAYS == 60


def test_purge_payments_deletes_only_finished_ones(monkeypatch):
    """Ожидающая оплаты заявка не должна исчезнуть: человек ещё может заплатить."""
    cur = _spy(monkeypatch, [[{"payment_id": 1}, {"payment_id": 2}]])

    removed = models.purge_old_payments(60)

    assert removed == 2
    sql, params = cur.executed[0]
    assert "DELETE FROM payments" in sql
    assert "status IN ('succeeded', 'cancelled', 'failed', 'canceled')" in sql
    assert "'pending'" not in sql
    assert params == (60,)
    assert "COALESCE(paid_at, created_at)" in sql


def test_purge_payments_quiet_when_empty(monkeypatch):
    _spy(monkeypatch, [[]])

    assert models.purge_old_payments(60) == 0
