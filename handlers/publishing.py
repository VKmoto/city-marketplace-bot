"""Публикация одобренного объявления в канале — в одном месте.

Публикуют трое: модератор (кнопка «Одобрить»), админ (своя очередь модерации) и
оплата (когда продавец заплатил за размещение). Раньше код был продублирован в
`handlers.admin` и `handlers.moderator`, и любая правка поста расходилась между ними.
"""
import asyncio
import logging
from typing import Optional

from keyboards import kb_listing_post
from max_api import MaxAPI
from models import (
    set_listing_photo_urls,
    approve_listing_in_channel,
    get_listing,
    get_listing_photos,
    log_action,
    release_listing_claim,
    set_listing_channel_status,
    set_listing_message_id,
)
from utils import audit
from utils.common import (
    extract_message_id,
    listing_post,
    mini_app_link,
    photos_to_attachments,
    published_photo_urls,
)

logger = logging.getLogger("bot.publish")


async def publish_listing_to_channel(
    api: MaxAPI, listing_id: int, channel_id: int, moderator_id: Optional[int] = None
) -> dict:
    """Публикует пост объявления в канале и переводит его в статус active.

    Возвращает `{"ok": bool, "mid": str|None, "error": str}`. Объявление должно быть
    уже занято под публикацию (`claim_listing_for_channel`) — при ошибке MAX заявка
    освобождается, чтобы его можно было попробовать снова.
    """
    listing = get_listing(listing_id)
    if not listing:
        return {"ok": False, "mid": None, "error": "объявление не найдено"}

    photos = get_listing_photos(listing_id)
    try:
        bot_username = await api.get_username()
    except Exception:
        logger.exception("Не удалось получить username бота")
        bot_username = ""
    # Обе кнопки ведут в мини-приложение: подача и подборка похожих
    submit_link = mini_app_link(bot_username, "create")
    similar_link = mini_app_link(bot_username, f"similar_{listing_id}")
    post_text, post_format = listing_post(listing)

    attachments = photos_to_attachments(photos) + [
        kb_listing_post(listing, submit_link, similar_link)
    ]
    resp = await api.send_message(
        chat_id=channel_id, text=post_text, format=post_format, attachments=attachments,
    )
    if isinstance(resp, dict) and "error" in resp and submit_link:
        # Ссылка в кнопке могла не понравиться MAX — публикуем с кнопками-действиями
        logger.warning(
            "Пост %s с кнопками-ссылками отклонён (%s) — публикую с действиями",
            listing_id, resp.get("error"),
        )
        attachments = photos_to_attachments(photos) + [kb_listing_post(listing)]
        resp = await api.send_message(
            chat_id=channel_id, text=post_text, format=post_format,
            attachments=attachments,
        )
    if not isinstance(resp, dict) or "error" in resp:
        error = (resp or {}).get("error") if isinstance(resp, dict) else "пустой ответ MAX"
        logger.error("Не удалось опубликовать объявление %s: %s", listing_id, error)
        release_listing_claim(listing_id, channel_id)
        log_action(
            moderator_id, audit.ACTION_PUBLISH_FAIL, "listing", listing_id, channel_id,
            details=str(error),
        )
        return {"ok": False, "mid": None, "error": str(error)}

    channel_msg_id = extract_message_id(resp)
    if channel_msg_id:
        set_listing_message_id(listing_id, channel_id, channel_msg_id)

    # В ответе MAX приходят настоящие ссылки на картинки — сохраняем их, чтобы
    # каталог мини-приложения показывал фото, а не серую заглушку.
    try:
        saved = set_listing_photo_urls(listing_id, published_photo_urls(resp))
        if saved:
            logger.info("Ссылки на фото объявления %s сохранены: %s", listing_id, saved)
    except Exception:
        logger.exception("Не удалось сохранить ссылки на фото объявления %s", listing_id)

    approve_listing_in_channel(listing_id, channel_id, moderator_id or 0)
    log_action(moderator_id, audit.ACTION_APPROVE, "listing", listing_id, channel_id)
    logger.info("Объявление %s опубликовано в канале %s", listing_id, channel_id)
    return {"ok": True, "mid": channel_msg_id, "error": ""}


async def refresh_post_buttons(
    api: MaxAPI, *, apply: bool = True, limit: int = 1000
) -> dict:
    """Пересобирает текст и клавиатуру в уже опубликованных постах.

    Нужно после смены набора кнопок: они часть сообщения, поэтому старые посты
    сохраняют прежние кнопки. Пост собирается из тех же данных, что при публикации
    (текст объявления + сохранённые фото + актуальная клавиатура), поэтому фото и
    форматирование не теряются.

    `apply=False` — только посчитать, ничего не менять.
    """
    from models import get_published_posts

    posts = get_published_posts(limit=limit)
    try:
        bot_username = await api.get_username()
    except Exception:
        logger.exception("Не удалось получить username бота для пересборки кнопок")
        bot_username = ""
    submit_link = mini_app_link(bot_username, "create")

    report = {"total": len(posts), "updated": 0, "failed": 0, "errors": []}
    for row in posts:
        listing = get_listing(row["listing_id"])
        if not listing:
            report["failed"] += 1
            report["errors"].append(f"объявление {row['listing_id']} не найдено")
            continue
        text, post_format = listing_post(listing)
        keyboard = kb_listing_post(
            listing,
            submit_link,
            mini_app_link(bot_username, f"similar_{listing['listing_id']}"),
        )
        attachments = photos_to_attachments(
            get_listing_photos(listing["listing_id"])
        ) + [keyboard]
        if not apply:
            continue
        updated_message = await api.update_message_result(
            row["message_id"], text, attachments=attachments, format=post_format
        )
        if updated_message:
            report["updated"] += 1
            try:
                urls = published_photo_urls(updated_message)
                if urls:
                    set_listing_photo_urls(listing["listing_id"], urls)
            except Exception:
                logger.exception(
                    "Не удалось обновить ссылки на фото объявления %s",
                    listing["listing_id"],
                )
        else:
            report["failed"] += 1
            report["errors"].append(
                f"пост {row['message_id']} в канале {row['channel_id']}"
            )
        # Не частим: MAX ограничивает частоту правок
        await asyncio.sleep(0.15)

    logger.info(
        "Пересборка кнопок постов: всего %s, обновлено %s, ошибок %s (apply=%s)",
        report["total"], report["updated"], report["failed"], apply,
    )
    return report


async def requires_payment(
    api: MaxAPI, listing: dict, channel_id: int, moderator_id: Optional[int] = None
) -> dict:
    """Проверяет, платное ли размещение в этом разделе, и готовит заявку на оплату.

    Вызывается после `claim_listing_for_channel` и до публикации: если раздел платный,
    объявление переходит в `awaiting_payment`, а продавец получает заявку с ценой.
    Возвращает `{"needed": bool, "price": Decimal|None, "payment_id": int|None}`.
    """
    from models import create_payment, find_placement_price, get_pending_placement_payment

    listing_id = listing["listing_id"]
    price = find_placement_price(channel_id, listing.get("category_id"))
    if not price:
        return {"needed": False, "price": None, "payment_id": None}

    set_listing_channel_status(listing_id, channel_id, "awaiting_payment")
    pending = get_pending_placement_payment(listing_id, channel_id)
    payment_id = pending["payment_id"] if pending else create_payment(
        listing_id=listing_id,
        user_id=listing["seller_id"],
        amount=price,
        days=0,
        kind="placement",
        channel_id=channel_id,
        category_id=listing.get("category_id"),
        approved_by=moderator_id,
    )
    log_action(
        moderator_id, audit.ACTION_APPROVE, "listing", listing_id, channel_id,
        details=f"одобрено, ждёт оплаты размещения: {price} ₽",
    )
    await _notify_seller_about_payment(api, listing, channel_id, price, payment_id)
    await _notify_admin_about_placement(api, listing, channel_id, price, payment_id)
    logger.info(
        "Объявление %s в канале %s ждёт оплаты размещения: %s ₽ (заявка #%s)",
        listing_id, channel_id, price, payment_id,
    )
    return {"needed": True, "price": price, "payment_id": payment_id}


async def _notify_seller_about_payment(
    api: MaxAPI, listing: dict, channel_id: int, price, payment_id: int
) -> None:
    """Продавцу — сообщение с кнопкой оплаты: это действие, а не эфемерная плашка."""
    from keyboards import inline_kb
    from models import get_channel

    channel = get_channel(channel_id) or {}
    try:
        await api.send_message(
            user_id=listing["seller_id"],
            text=(
                f"✅ Объявление «{listing['title']}» одобрено модератором.\n\n"
                f"💳 Размещение в канале «{channel.get('title') or channel_id}» "
                f"платное: {price} ₽ — разово, за само размещение.\n\n"
                "После оплаты объявление появится в канале автоматически."
            ),
            attachments=[inline_kb([
                [("💳 Оплатить", f"pay:{payment_id}")],
                [("📋 Мои объявления", "my_listings")],
            ])],
        )
    except Exception:
        logger.exception("Не удалось отправить продавцу заявку на оплату размещения")


async def _notify_admin_about_placement(
    api: MaxAPI, listing: dict, channel_id: int, price, payment_id: int
) -> None:
    from config import ADMIN_USER_ID
    from keyboards import inline_kb
    from models import get_channel
    from utils import notify

    if not ADMIN_USER_ID:
        return
    channel = get_channel(channel_id) or {}
    try:
        await notify.send_service(
            api, ADMIN_USER_ID,
            (
                "💰 Заявка на оплату размещения\n\n"
                f"📦 {listing['title']}\n"
                f"📢 {channel.get('title') or channel_id} "
                f"({channel.get('city') or '—'})\n"
                f"💵 {price} ₽\n"
                f"👤 Продавец: {listing['seller_id']}\n"
                f"🆔 Заявка #{payment_id}"
            ),
            keyboard=inline_kb([
                [("💰 Открыть платежи", "admin_payments"), ("✅  ОК", "dismiss")]
            ]),
        )
    except Exception:
        logger.exception("Не удалось уведомить админа о заявке на размещение")
