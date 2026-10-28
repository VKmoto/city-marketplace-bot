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


async def activate_paid_payment(api: MaxAPI, payment: dict) -> bool:
    """Заявка оплачена: закрываем её, включаем услугу и говорим продавцу.

    Единая точка для двух путей: уведомление банка (`process_payment_notification`)
    и сверка по возвращении из оплаты (`/api/miniapp/payments/sync`). Второй нужен,
    когда уведомление не дошло: деньги списаны, а услуга молчит. `False` — заявку
    уже обработали раньше (повторное уведомление ничего не включает дважды).
    """
    if not models.mark_payment_succeeded(payment["payment_id"]):
        return False
    text = await apply_successful_payment(api, payment)
    try:
        from utils import notify

        await notify.send_service(api, payment["user_id"], text)
    except Exception:
        logger.exception("Не удалось уведомить продавца об оплате")
    return True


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

    if (payment.get("kind") or "promotion") == "pin":
        return await _activate_pin(api, payment, title)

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


async def _activate_pin(api: MaxAPI, payment: dict, title: str) -> str:
    """Закрепляет пост объявления в канале города на оплаченный срок."""
    channel_id = payment.get("channel_id")
    listing_id = payment["listing_id"]
    days = int(payment.get("days") or 0)
    if not channel_id or days <= 0:
        await _notify_admin(
            api,
            f"⚠️ Оплата закрепа #{payment.get('payment_id')} пришла без канала или срока — "
            "нужно вернуть деньги и разобраться.",
        )
        return "⚠️ Оплата получена, но закрепить нечего — администратор уже знает."

    mid = ""
    try:
        for target in models.get_listing_post_targets(listing_id):
            if int(target.get("channel_id") or 0) == int(channel_id):
                mid = str(target.get("message_id") or "")
                break
    except Exception:
        logger.exception(
            "Не удалось найти пост объявления %s в канале %s", listing_id, channel_id
        )
    if not mid:
        await _notify_admin(
            api,
            f"⚠️ Оплата закрепа получена, но поста объявления «{title}» в канале "
            f"{channel_id} нет — закреплять нечего, нужен возврат.",
        )
        return "⚠️ Оплата получена, но пост не найден — администратор уже знает."

    header_mid = await _current_header_mid(api, channel_id)
    if not models.take_channel_pin(channel_id, listing_id, mid, header_mid, days):
        busy = models.get_channel_pin(channel_id) or {}
        await _notify_admin(
            api,
            f"⚠️ Оплата закрепа получена, но место в канале {channel_id} уже занято "
            f"до {busy.get('until')}. Нужен возврат.",
        )
        return "⚠️ Место закрепа уже занято — администратор свяжется по возврату."

    try:
        await api.pin_message(channel_id, mid, notify=True)
    except Exception:
        logger.exception("Не удалось закрепить пост %s в канале %s", mid, channel_id)
        models.drop_channel_pin(channel_id)
        await _notify_admin(
            api,
            f"⚠️ Оплата закрепа получена, но закрепить пост в канале {channel_id} "
            "не удалось — нужен возврат или повтор вручную.",
        )
        return "⚠️ Оплата получена, но закрепить не удалось — администратор уже знает."

    return f"📌 Оплата получена: объявление «{title}» закреплено в канале на {days} дн."


async def _current_header_mid(api: MaxAPI, channel_id: int) -> str:
    """mid нашей шапки, если она сейчас закреплена (чужой закреп не трогаем)."""
    try:
        channel = models.get_channel(channel_id) or {}
    except Exception:
        logger.exception("Не удалось прочитать канал %s", channel_id)
        channel = {}
    saved = str(channel.get("header_mid") or "")
    if saved:
        return saved
    # Старые строки без header_mid: узнаём шапку по стандартному началу текста
    try:
        pinned = await api.get_pinned_message(channel_id)
    except Exception:
        logger.exception("Не удалось прочитать закреп канала %s", channel_id)
        return ""
    message = (pinned or {}).get("message") or {}
    body = message.get("body") or {}
    mid = str(body.get("mid") or "")
    text = str(body.get("text") or "")
    return mid if mid and text.startswith("Добро пожаловать") else ""


async def release_channel_pin(
    api: MaxAPI, channel_id: int, header_mid: str = ""
) -> bool:
    """Снимает платный закреп канала и возвращает нашу шапку.

    Нужен не только по истечении срока: объявление могут удалить или убрать из
    города. Место в шапке нельзя держать оплаченным мёртвым объявлением — сразу
    возвращаем шапку канала. `header_mid` берём из строки закрепа, а если её уже
    нет — из самого канала.
    """
    try:
        await api.unpin_message(channel_id)
    except Exception:
        logger.warning("Не удалось снять закреп в канале %s", channel_id)

    header_mid = str(header_mid or "")
    if not header_mid:
        try:
            channel = models.get_channel(channel_id) or {}
            header_mid = str(channel.get("header_mid") or "")
        except Exception:
            logger.exception("Не удалось прочитать канал %s", channel_id)

    restored = False
    if header_mid:
        try:
            resp = await api.pin_message(channel_id, header_mid, notify=False)
            restored = isinstance(resp, dict) and "error" not in resp
        except Exception:
            logger.warning(
                "Не удалось вернуть шапку %s в канале %s", header_mid, channel_id
            )
    if not restored:
        restored = await _publish_and_pin_header(api, channel_id)

    models.drop_channel_pin(channel_id)
    logger.info(
        "Закреп в канале %s снят, шапка %s",
        channel_id, "возвращена" if restored else "не вернулась — нужна проверка",
    )
    return restored


async def release_expired_pins(api: MaxAPI) -> int:
    """Снимает истёкшие платные закрепы и возвращает нашу шапку.

    Вызывается фоновой задачей: место в шапке канала должно освободиться само,
    иначе там навсегда останется чужое объявление.
    """
    pins = models.get_expired_pins()
    for pin in pins:
        await release_channel_pin(
            api, int(pin["channel_id"]), header_mid=str(pin.get("header_mid") or "")
        )
    return len(pins)


async def _publish_and_pin_header(api: MaxAPI, channel_id: int) -> bool:
    """Публикует шапку заново и закрепляет её (если вернуть старую не вышло)."""
    from keyboards import kb_channel_header
    from utils.common import bot_deep_link, extract_message_id

    try:
        channel = models.get_channel(channel_id) or {}
        bot_url = bot_deep_link(await api.get_username(), f"ch_{channel_id}")
        resp = await api.publish_channel_header(
            channel_id, kb_channel_header(bot_url),
            text=models.channel_header_text(channel),
        )
        mid = extract_message_id(resp)
        if not mid:
            return False
        models.set_channel_header_mid(channel_id, mid)
        pinned = await api.pin_message(channel_id, mid, notify=False)
        return isinstance(pinned, dict) and "error" not in pinned
    except Exception:
        logger.exception("Не удалось опубликовать шапку в канале %s", channel_id)
        return False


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
