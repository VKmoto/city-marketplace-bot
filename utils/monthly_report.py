"""Ежемесячная сводка по платежам: что пришло, сколько выплачено владельцам.

Зачем: налоговые данные бот не считает (налог платится по итогам месяца в ЮKassa
и «Мой налог»), но владельцу нужна возможность сверить суммы — сколько поступило
за месяц, из чего это сложилось и сколько ушло каналам. Сводка приходит в MAX
и остаётся в переписке как отчёт.
"""
import logging
from datetime import datetime
from typing import Optional

from database import db_cursor
from utils import timefmt
from utils.common import fmt_money

logger = logging.getLogger("bot.monthly")


def _previous_month_start(moment: datetime) -> datetime:
    """Первое число предыдущего месяца (без dateutil: только datetime)."""
    year, month = moment.year, moment.month - 1
    if month == 0:
        year, month = year - 1, 12
    return moment.replace(year=year, month=month, day=1, hour=0, minute=0,
                          second=0, microsecond=0)


def collect_month_stats(moment: Optional[datetime] = None) -> dict:
    """Считает показатели прошлого месяца: поступления, типы, каналы, выплаты."""
    now = moment or timefmt.now()
    start = _previous_month_start(now)
    end = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    stats: dict = {
        "start": start,
        "end": end,
        "total": 0,
        "count": 0,
        "by_kind": {},
        "by_channel": [],
        "payouts_total": 0,
        "payouts_count": 0,
    }
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS total,
                   COUNT(*) AS cnt
            FROM payments
            WHERE status = 'succeeded'
              AND COALESCE(paid_at, created_at) >= %s
              AND COALESCE(paid_at, created_at) < %s
            """,
            (start, end),
        )
        row = cur.fetchone() or {}
        stats["total"] = row.get("total") or 0
        stats["count"] = int(row.get("cnt") or 0)

        cur.execute(
            """
            SELECT COALESCE(kind, 'promotion') AS kind,
                   COALESCE(SUM(amount), 0) AS total,
                   COUNT(*) AS cnt
            FROM payments
            WHERE status = 'succeeded'
              AND COALESCE(paid_at, created_at) >= %s
              AND COALESCE(paid_at, created_at) < %s
            GROUP BY COALESCE(kind, 'promotion')
            """,
            (start, end),
        )
        for item in cur.fetchall() or []:
            stats["by_kind"][item["kind"]] = {
                "total": item["total"] or 0,
                "count": int(item["cnt"] or 0),
            }

        # Начисления каналам за тот же месяц — по строкам payment_channels
        cur.execute(
            """
            SELECT pc.channel_id,
                   COALESCE(c.title, CAST(pc.channel_id AS TEXT)) AS title,
                   COALESCE(SUM(pc.amount), 0) AS accrued
            FROM payment_channels pc
            JOIN payments p ON p.payment_id = pc.payment_id
            LEFT JOIN channels c ON c.channel_id = pc.channel_id
            WHERE p.status = 'succeeded'
              AND COALESCE(p.paid_at, p.created_at) >= %s
              AND COALESCE(p.paid_at, p.created_at) < %s
            GROUP BY pc.channel_id, c.title
            ORDER BY accrued DESC
            """,
            (start, end),
        )
        stats["by_channel"] = [
            {"channel_id": r["channel_id"], "title": r["title"],
             "accrued": r["accrued"] or 0}
            for r in cur.fetchall() or []
        ]

        cur.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt
            FROM channel_payouts
            WHERE created_at >= %s AND created_at < %s
            """,
            (start, end),
        )
        row = cur.fetchone() or {}
        stats["payouts_total"] = row.get("total") or 0
        stats["payouts_count"] = int(row.get("cnt") or 0)

    return stats


def monthly_report_text(stats: dict) -> str:
    """Текст сводки для MAX: суммы, разбивка по типам и каналам, выплаты."""
    start = stats["start"]
    lines = [
        f"📊 Сводка за {start.strftime('%m.%Y')}",
        "",
        f"💰 Поступления: {fmt_money(stats['total'])} · платежей: {stats['count']}",
    ]
    kind_names = {"promotion": "выделение объявления", "placement": "размещение в разделе"}
    if stats["by_kind"]:
        lines.append("")
        for kind, data in stats["by_kind"].items():
            name = kind_names.get(kind, kind)
            lines.append(f"• {name}: {fmt_money(data['total'])} ({data['count']})")

    if stats["by_channel"]:
        lines.append("")
        lines.append("Начислено каналам:")
        for item in stats["by_channel"]:
            lines.append(f"• {item['title']}: {fmt_money(item['accrued'])}")

    lines.append("")
    if stats["payouts_count"]:
        lines.append(
            f"💸 Выплачено владельцам: {fmt_money(stats['payouts_total'])} "
            f"({stats['payouts_count']} выпл.)"
        )
    else:
        lines.append("💸 Выплат владельцам за месяц не было")

    # Налог считает сам владелец сервиса — бот только показывает базу
    if stats["total"]:
        tax_preview = float(stats["total"]) * 0.06
        lines.append(f"🧾 6% с поступлений: ≈ {fmt_money(tax_preview)} (для сверки)")
    lines.append("")
    lines.append("Налог платится в «Мой налог» по факту поступлений в ЮKassa.")
    return "\n".join(lines)
