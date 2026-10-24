"""Часовая сводка для админа: текст, «есть ли о чём сообщать» и расписание.

Вынесено из `bot.py`, чтобы сводку мог собрать и админ по кнопке «показать сейчас»,
не импортируя точку входа приложения (это дало бы циклический импорт).
"""
import logging

logger = logging.getLogger("bot.summary")

QUIET_INTERVAL_SECONDS = 24 * 60 * 60


def build_summary() -> tuple[str, bool]:
    """Текст сводки и признак «есть о чём сообщать».

    Сводка «по делу»: если очередь пуста и новых жалоб нет, беспокоить админа
    каждый час незачем — такую сводку присылаем не чаще раза в сутки.
    """
    from models import (
        count_unreviewed_reports,
        get_active_channels,
        get_pending_count_all,
        get_pending_listings_count,
    )

    total = get_pending_count_all()
    reports = count_unreviewed_reports()
    lines = ["📊 Сводка за час:", f"⏳ На модерации всего: {total}"]
    for ch in get_active_channels():
        cnt = get_pending_listings_count(ch["channel_id"])
        if cnt:
            lines.append(f"• {ch['title']}: {cnt}")
    if reports:
        lines.append(f"🚩 Новых жалоб: {reports}")
    if total == 0 and reports == 0:
        lines.append("Очередь пуста, новых жалоб нет ✅")
    return "\n".join(lines), (total > 0 or reports > 0)


def summary_is_due(has_news: bool, last_quiet_at: float, now: float) -> bool:
    """Сводка без новостей отправляется не чаще раза в сутки."""
    return has_news or (now - last_quiet_at) >= QUIET_INTERVAL_SECONDS
