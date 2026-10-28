"""Журнал действий: коды, названия и форматирование записей.

Журнал отвечает на вопросы «кто это сделал и когда». Без него спорные ситуации
(кто одобрил или отклонил объявление, кто снял модератора) неразрешимы.
"""
from typing import Optional

from utils import timefmt

ACTION_APPROVE = "listing_approve"
ACTION_REJECT = "listing_reject"
ACTION_PUBLISH_FAIL = "listing_publish_fail"
ACTION_CHANNEL_PAUSE = "channel_pause"
ACTION_CHANNEL_UNPAUSE = "channel_unpause"
ACTION_CHANNEL_RENAME = "channel_rename"
ACTION_CHANNEL_LEAVE = "channel_leave"
ACTION_CHANNEL_ADD = "channel_add"
ACTION_CHANNEL_DEL = "channel_del"
ACTION_MOD_ASSIGN = "moderator_assign"
ACTION_MOD_REMOVE = "moderator_remove"
ACTION_OWNER_SET = "channel_owner_set"
ACTION_QUIET_ON = "quiet_mode_on"
ACTION_QUIET_OFF = "quiet_mode_off"
ACTION_REPORT_CREATED = "report_created"
ACTION_LISTING_CREATED = "listing_created"
ACTION_LISTING_AUTOPAUSE = "listing_autopause"
ACTION_LISTING_RESTORE = "listing_restore"
ACTION_LISTING_DELETE = "listing_delete"
ACTION_LISTING_EDIT = "listing_edit"
ACTION_SELLER_BLOCK = "seller_block"
ACTION_SELLER_UNBLOCK = "seller_unblock"
ACTION_PROMO_REQUEST = "promotion_request"
ACTION_PROMO_ACTIVATED = "promotion_activated"
ACTION_PAYMENT_CREATED = "payment_created"
ACTION_PAYMENT_CANCELLED = "payment_cancelled"
ACTION_PLACEMENT_PRICE = "placement_price"
ACTION_PLACEMENT_PAID = "placement_paid"
ACTION_PAYOUT = "channel_payout"
ACTION_PAYOUT_PERCENT = "payout_percent"
ACTION_USER_FORGET = "user_forget"

_TITLES = {
    ACTION_APPROVE: "✅ Объявление одобрено",
    ACTION_REJECT: "❌ Объявление отклонено",
    ACTION_PUBLISH_FAIL: "⚠️ Публикация не удалась",
    ACTION_CHANNEL_PAUSE: "⏸ Канал на паузе",
    ACTION_CHANNEL_UNPAUSE: "▶️ Канал включён",
    ACTION_CHANNEL_RENAME: "✏️ Канал переименован",
    ACTION_CHANNEL_LEAVE: "🚪 Сотрудничество прекращено",
    ACTION_CHANNEL_ADD: "➕ Канал добавлен",
    ACTION_CHANNEL_DEL: "🗑 Канал удалён",
    ACTION_MOD_ASSIGN: "👤 Модератор назначен",
    ACTION_MOD_REMOVE: "👤 Модератор снят",
    ACTION_OWNER_SET: "👑 Владелец канала изменён",
    ACTION_QUIET_ON: "🔕 Тихий режим включён",
    ACTION_QUIET_OFF: "🔔 Тихий режим выключен",
    ACTION_REPORT_CREATED: "🚩 Жалоба на объявление",
    ACTION_LISTING_CREATED: "📥 Объявление подано",
    ACTION_LISTING_AUTOPAUSE: "⏸ Объявление скрыто по жалобам",
    ACTION_LISTING_RESTORE: "↩️ Объявление возвращено в каталог",
    ACTION_LISTING_DELETE: "🗑 Объявление удалено",
    ACTION_LISTING_EDIT: "✏️ Объявление изменено продавцом",
    ACTION_SELLER_BLOCK: "🚫 Продавец заблокирован",
    ACTION_SELLER_UNBLOCK: "✅ Продавец разблокирован",
    ACTION_PROMO_REQUEST: "⬆️ Заявка на продвижение",
    ACTION_PROMO_ACTIVATED: "⭐ Продвижение включено",
    ACTION_PAYMENT_CREATED: "💳 Заявка на оплату",
    ACTION_PAYMENT_CANCELLED: "❌ Платёж отклонён",
    ACTION_PLACEMENT_PRICE: "💳 Цена размещения",
    ACTION_PLACEMENT_PAID: "💳 Размещение оплачено",
    ACTION_PAYOUT: "💸 Выплата каналу",
    ACTION_PAYOUT_PERCENT: "💸 Доля владельца",
    ACTION_USER_FORGET: "🗑 Персональные данные удалены",
}


def title(action: Optional[str]) -> str:
    return _TITLES.get(action or "", action or "?")


def format_entry(row: dict) -> str:
    """Одна запись журнала в виде строки для сообщения в чате."""
    who = row.get("username") or row.get("actor_id") or "?"
    # Время в БД — UTC, пользователю показываем местное (см. utils/timefmt.py)
    stamp = timefmt.fmt(row.get("created_at"))
    line = f"{stamp} · {title(row.get('action'))} · {who}"
    if row.get("entity"):
        line += f" · {row['entity']} #{row['entity_id']}"
    if row.get("details"):
        line += f"\n     {row['details']}"
    return line


def format_log(rows: list[dict], limit_chars: int = 3900) -> str:
    """Склеивает записи в один текст, не превышая лимит сообщения MAX."""
    text = "\n".join(format_entry(r) for r in rows)
    return text[:limit_chars]
