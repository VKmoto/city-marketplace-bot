"""Что включается после подтверждения оплаты.

Оплата одна на два вида услуг: продвижение объявления (`kind='promotion'`) и разовое
размещение в платном разделе канала (`kind='placement'`). Здесь единая точка: и админ
(подтверждает вручную), и ЮKassa (webhook) вызывают одно и то же, иначе услуга
включалась бы по-разному в зависимости от того, кто подтвердил платёж.
"""
import logging

import models
from config import ADMIN_USER_ID
from max_api import MaxAPI

logger = logging.getLogger("bot.billing")


async def apply_successful_payment(api: MaxAPI, payment: dict) -> str:
    """Включает оплаченную услугу и возвращает текст сообщения продавцу."""
    title = _listing_title(payment)
    # Сначала учёт: разносим сумму по каналам, чтобы начисление не потерялось,
    # даже если публикация или подсветка упадут
    try:
        models.distribute_payment_to_channels(payment)
    except Exception:
        logger.exception("Не удалось разнести платёж #%s по каналам", payment.get("payment_id"))

    if (payment.get("kind") or "promotion") == "placement":
        return await _publish_paid_placement(api, payment, title)

    days = payment.get("days") or 0
    if days <= 0:
        return "✅ Оплата получена."
    models.activate_promotion(payment["listing_id"], days)
    try:
        from handlers.seller import _sync_channel_posts

        await _sync_channel_posts(api, payment["listing_id"])
    except Exception:
        logger.exception("Не удалось обновить пост после активации продвижения")
    return f"⭐ Оплата получена: объявление «{title}» поднято в каталоге на {days} дн."


async def apply_failed_payment(api: MaxAPI, payment: dict) -> str:
    """Оплата не состоялась: закрывает заявку и возвращает ситуацию в рабочее русло.

    Для размещения объявление возвращается в очередь модерации — иначе оно навсегда
    осталось бы в статусе «ждёт оплаты» и выпало из работы.
    """
    from models import mark_payment_cancelled, set_listing_channel_status

    if not mark_payment_cancelled(payment["payment_id"]):
        return "⏳ Эта заявка уже закрыта — ничего не меняю."

    title = _listing_title(payment)
    if (payment.get("kind") or "promotion") == "placement" and payment.get("channel_id"):
        try:
            set_listing_channel_status(payment["listing_id"], payment["channel_id"], "pending")
        except Exception:
            logger.exception(
                "Не удалось вернуть объявление %s в очередь модерации", payment["listing_id"]
            )
        return (
            f"❌ Оплата размещения не прошла: объявление «{title}» вернулось "
            "в очередь модерации. Оплатить можно снова после одобрения."
        )
    return (
        f"❌ Оплата не прошла: продвижение объявления «{title}» не включено. "
        "Можно попробовать ещё раз."
    )


def _listing_title(payment: dict) -> str:
    """Название объявления для текста. Не критично: сбой БД не должен ломать оплату."""
    listing_id = payment.get("listing_id")
    if not listing_id:
        return "объявление"
    try:
        listing = models.get_listing(listing_id)
    except Exception:
        logger.exception("Не удалось прочитать объявление %s после оплаты", listing_id)
        return "объявление"
    return (listing or {}).get("title") or "объявление"


async def _publish_paid_placement(api: MaxAPI, payment: dict, title: str) -> str:
    """Публикует оплаченное объявление в оплаченный канал."""
    from handlers.publishing import publish_listing_to_channel

    channel_id = payment.get("channel_id")
    if not channel_id:
        logger.error(
            "В заявке #%s нет канала — размещение публиковать некуда",
            payment.get("payment_id"),
        )
        await _notify_admin(
            api, f"⚠️ Оплата размещения #{payment.get('payment_id')} получена, "
                 "но в заявке нет канала. Нужно опубликовать вручную."
        )
        return "⚠️ Оплата получена, но канал потерялся — администратор уже знает."

    try:
        channel = models.get_channel(channel_id) or {}
    except Exception:
        logger.exception("Не удалось прочитать канал %s", channel_id)
        channel = {}
    channel_title = channel.get("title") or str(channel_id)

    result = await publish_listing_to_channel(
        api, payment["listing_id"], channel_id, payment.get("approved_by")
    )
    if not result.get("ok"):
        logger.error(
            "Оплата размещения получена, но публикация не удалась (объявление %s, канал %s): %s",
            payment["listing_id"], channel_id, result.get("error"),
        )
        await _notify_admin(
            api,
            f"⚠️ Оплата размещения получена, но объявление «{title}» не опубликовалось "
            f"в канале «{channel_title}».\n"
            f"Причина: {result.get('error')}\n"
            "Опубликуй вручную или верни объявление в модерацию.",
        )
        return (
            "⚠️ Оплата получена, но опубликовать не удалось — администратор уже знает "
            "и разберётся."
        )
    await _notify_owner_about_placement(
        api, channel, channel_id, title, payment.get("amount")
    )
    return (
        f"✅ Оплата получена: объявление «{title}» опубликовано в канале "
        f"«{channel_title}»."
    )


async def _notify_owner_about_placement(
    api: MaxAPI, channel: dict, channel_id: int, title: str, amount
) -> None:
    """Владельцу канала — плашка о новом платном размещении и его заработке.

    Информация, а не действие: кнопок нет, живёт до следующего действия владельца.
    Владелец видит, что деньги капают, и не звонит с вопросом «сколько набежало».
    """
    owner_id = (channel or {}).get("owner_user_id")
    if not owner_id:
        return
    try:
        from utils import notify
        from utils.common import fmt_money

        accrual = models.get_channel_accrual(channel_id)
        percent = int(accrual.get("owner_share_percent") or 100)
        total = float(accrual.get("accrued") or 0)
        to_pay = total * percent / 100
        text = (
            f"💳 Новое платное размещение в канале "
            f"«{channel.get('title') or channel_id}»:\n"
            f"📦 {title} — {fmt_money(amount)}\n\n"
            f"💰 Начислено за всё время: {fmt_money(total)}\n"
            f"➡️ К выплате тебе: {fmt_money(to_pay)} ({percent}%)"
        )
        await notify.send_warning(api, owner_id, text)
    except Exception:
        logger.exception("Не удалось уведомить владельца канала %s об оплате", channel_id)


async def _notify_admin(api: MaxAPI, text: str) -> None:
    if not ADMIN_USER_ID:
        return
    try:
        from utils import notify

        await notify.send_warning(api, ADMIN_USER_ID, text)
    except Exception:
        logger.exception("Не удалось уведомить админа о проблеме с оплатой")
