"""
Роль «Модератор» (владелец канала). Ограниченный доступ: только свой канал.
"""
import logging
from typing import Optional

from config import ADMIN_USER_ID
from max_api import MaxAPI
from models import (
    is_moderator_of,
    get_moderator_channels,
    get_listings_for_moderation,
    get_pending_listings_count,
    get_listing,
    get_listing_photos,
    approve_listing_in_channel,
    release_listing_claim,
    claim_listing_for_channel,
    reject_listing_in_channel,
    set_listing_message_id,
    set_channel_paused,
    update_channel_title,
    mark_channel_messages_deleted,
    end_channel_cooperation,
    get_stats_for_channel,
)
from keyboards import (
    kb_moderator_menu,
    kb_moderation,
    kb_moderator_channel,
    kb_confirm_leave,
    kb_back,
    kb_moderator_settings,
    inline_kb,
)
from utils import fsm
from utils.fsm import S
from utils.common import (
    extract_message_id,
    fmt_price,
    listing_card_text,
    photos_to_attachments,
    send_new,
    edit,
    render,
)

logger = logging.getLogger("bot.moderator")


def _fmt_listing_card(listing: dict, photos_count: int = 0) -> str:
    return listing_card_text(listing, photos_count, show_seller_id=True)


def _publish_post_text(listing: dict) -> str:
    text = f"📦 {listing['title']}\n💰 {fmt_price(listing.get('price'))}\n"
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}"
    return text


def _moderator_channel_id(user_id: int) -> Optional[int]:
    chans = get_moderator_channels(user_id)
    return chans[0]["channel_id"] if chans else None


# ==================== Экраны ====================

async def _show_next(user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int) -> None:
    pending = get_listings_for_moderation(channel_id, limit=1)
    if not pending:
        fsm.update_data(user_id, current_listing_id=None, current_channel_id=None)
        fsm.set_state(user_id, S.IDLE)
        await render(user_id, api, msg_id, "Очередь пуста. Отдыхай! ☕", kb_moderator_menu())
        return
    listing = pending[0]
    photos = get_listing_photos(listing["listing_id"])
    text = _fmt_listing_card(listing, len(photos))
    attachments = photos_to_attachments(photos) + [kb_moderation()]
    fsm.update_data(
        user_id,
        current_listing_id=listing["listing_id"],
        current_channel_id=channel_id,
    )
    fsm.set_state(user_id, "mod_moderating")
    await render(user_id, api, msg_id, text, attachments=attachments)


async def _render_channel_card(user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int) -> None:
    from models import get_channel
    ch = get_channel(channel_id)
    if not ch:
        return
    status = "⏸ Пауза" if ch["is_paused"] else "🟢  Активен"
    text = (
        f"📢  {ch['title']}\n"
        f"🌍 Город: {ch['city']}\n"
        f"📊  Статус: {status}"
    )
    if ch.get("pause_reason"):
        text += f"\n💬  Причина паузы: {ch['pause_reason']}"
    await render(user_id, api, msg_id, text, kb_moderator_channel())


async def _leave_cooperation(user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int) -> None:
    from models import get_channel
    ch = get_channel(channel_id)
    if not ch:
        return

    mark_channel_messages_deleted(channel_id)
    end_channel_cooperation(channel_id, user_id)

    # Попытка выйти из канала
    try:
        await api.leave_chat(channel_id)
    except Exception:
        logger.exception("Не удалось выйти из канала %s", channel_id)
        try:
            await api.send_message(
                user_id=user_id,
                text="⚠️  Не удалось автоматически покинуть канал. Удали бота вручную.",
            )
        except Exception:
            pass

    # Уведомление админу
    if ADMIN_USER_ID:
        try:
            await api.send_message(
                user_id=ADMIN_USER_ID,
                text=f"⚠️  Канал «{ch['title']}» отказался от сотрудничества. Город удалён из каталога.",
            )
        except Exception:
            logger.exception("Не удалось уведомить админа")

    await edit(msg_id, api, "❌ Сотрудничество прекращено. Спасибо за работу!")


# ==================== Обработка callback ====================

async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    state, data, fsm_msg_id = fsm.get_state(user_id)
    msg_id = fsm_msg_id

    # === ВХОД ===
    if payload in ("mod_open", "mod_menu"):
        if not _moderator_channel_id(user_id):
            await edit(msg_id, api, "У тебя нет привязанных каналов.")
            return
        if payload == "mod_open":
            new_msg_id = await send_new(user_id, api, "🛡 Панель модератора", kb_moderator_menu())
            if new_msg_id:
                fsm.set_msg_id(user_id, new_msg_id)
        else:
            await edit(msg_id, api, "🛡 Панель модератора", kb_moderator_menu())
        return

    channel_id = _moderator_channel_id(user_id)
    if not channel_id:
        return

    # === Универсальный back ===
    if payload == "back":
        fsm.set_state(user_id, S.IDLE)
        if state == S.MOD_REJECT_REASON:
            await _show_next(user_id, api, msg_id, channel_id)
        else:
            await _render_channel_card(user_id, api, msg_id, channel_id)
        return

    # === МОДЕРАЦИЯ ===
    if payload == "modq_open":
        await _show_next(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_approve":
        await _approve(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_reject":
        fsm.set_state(user_id, S.MOD_REJECT_REASON)
        fsm.update_data(user_id, current_channel_id=channel_id)
        await edit(
            msg_id, api,
            "Напиши причину отклонения. Она будет отправлена продавцу.",
            kb_back(),
        )
        return

    # === СТАТИСТИКА ===
    if payload == "mod_stats":
        stats = get_stats_for_channel(channel_id)
        text = (
            f"📊  Статистика канала:\n\n"
            f"⏳ На модерации: {stats['pending']}\n"
            f"🟢  Активных: {stats['active']}\n"
            f"🔴  Продано: {stats['sold']}\n"
            f"⚫ Отклонено: {stats['rejected']}"
        )
        await edit(msg_id, api, text, kb_back())
        return

    # === МОЙ КАНАЛ ===
    if payload == "mod_channel":
        await _render_channel_card(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_channel_pause":
        fsm.set_state(user_id, S.MOD_PAUSE_REASON)
        fsm.update_data(user_id, channel_id=channel_id)
        await edit(
            msg_id, api,
            "Напиши причину паузы (её увидит только админ):",
            kb_back(),
        )
        return

    if payload == "mod_channel_rename":
        fsm.set_state(user_id, S.MOD_CH_RENAME)
        fsm.update_data(user_id, channel_id=channel_id)
        await edit(msg_id, api, "Введи новое название канала:", kb_back())
        return

    if payload == "mod_channel_leave":
        await edit(
            msg_id, api,
            "Вы уверены? Это действие:\n"
            "— удалит ваш город из каталога,\n"
            "— удалит все объявления вашего канала,\n"
            "— бот покинет ваш канал.\n\n"
            "Отменить будет невозможно.",
            kb_confirm_leave(),
        )
        return

    if payload == "mod_leave_confirm":
        await _leave_cooperation(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_settings":
        await edit(msg_id, api, "⚙️  Настройки модератора", kb_moderator_settings())
        return


async def _approve(user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int) -> None:
    _, data, _ = fsm.get_state(user_id)
    listing_id = data.get("current_listing_id")
    if not listing_id:
        await _show_next(user_id, api, msg_id, channel_id)
        return

    listing = get_listing(listing_id)
    if not listing:
        await _show_next(user_id, api, msg_id, channel_id)
        return

    # Атомарно занимаем объявление: повторное нажатие кнопки или повторный апдейт
    # от MAX (он ретраит, если не получил 200) не опубликует второй пост.
    if not claim_listing_for_channel(listing_id, channel_id):
        logger.info("Объявление %s в канале %s уже обработано", listing_id, channel_id)
        await _show_next(user_id, api, msg_id, channel_id)
        return

    photos = get_listing_photos(listing_id)
    kb = inline_kb([[("💬  Связаться с продавцом", f"contact:{listing_id}")]])
    attachments = photos_to_attachments(photos) + [kb]

    resp = await api.send_message(
        chat_id=channel_id, text=_publish_post_text(listing), attachments=attachments
    )
    if "error" in resp:
        logger.error("Не удалось опубликовать объявление %s: %s", listing_id, resp.get("error"))
        release_listing_claim(listing_id, channel_id)
        await edit(
            msg_id, api,
            "⚠️  Не удалось опубликовать объявление в канал. Попробуй ещё раз.",
            kb_back(),
        )
        return

    channel_msg_id = extract_message_id(resp)
    if channel_msg_id:
        set_listing_message_id(listing_id, channel_id, channel_msg_id)

    approve_listing_in_channel(listing_id, channel_id, user_id)

    try:
        await api.send_message(
            user_id=listing["seller_id"],
            text=f"✅ Твоё объявление «{listing['title']}» одобрено и опубликовано.",
        )
    except Exception:
        logger.exception("Не удалось уведомить продавца")

    await _show_next(user_id, api, msg_id, channel_id)


# ==================== Обработка текста ====================

async def on_message(message: dict, api: MaxAPI) -> None:
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return

    state, data, msg_id = fsm.get_state(user_id)
    body = message.get("body") or {}
    text = (body.get("text") or "").strip()

    channel_id = _moderator_channel_id(user_id)

    if state == S.MOD_PAUSE_REASON:
        if len(text) < 3:
            await edit(msg_id, api, "❌ Слишком короткая причина. Ещё раз:", kb_back())
            return
        ch_id = data.get("channel_id") or channel_id
        if ch_id:
            set_channel_paused(ch_id, True, reason=text)
            if ADMIN_USER_ID:
                try:
                    await api.send_message(
                        user_id=ADMIN_USER_ID,
                        text=f"⚠️  Канал {ch_id} поставлен на паузу. Причина: {text}",
                    )
                except Exception:
                    pass
        fsm.set_state(user_id, S.IDLE)
        if ch_id:
            await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if state == S.MOD_CH_RENAME:
        if len(text) < 2:
            await edit(msg_id, api, "❌ Слишком короткое. Ещё раз:", kb_back())
            return
        ch_id = data.get("channel_id") or channel_id
        if ch_id:
            update_channel_title(ch_id, text)
        fsm.set_state(user_id, S.IDLE)
        if ch_id:
            await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if state == S.MOD_REJECT_REASON:
        if len(text) < 3:
            await edit(msg_id, api, "❌ Слишком короткая причина. Ещё раз:", kb_back())
            return
        listing_id = data.get("current_listing_id")
        ch_id = data.get("current_channel_id") or channel_id
        if listing_id and ch_id:
            listing = get_listing(listing_id)
            reject_listing_in_channel(listing_id, ch_id, text, user_id)
            if listing:
                try:
                    await api.send_message(
                        user_id=listing["seller_id"],
                        text=f"❌ Твоё объявление «{listing['title']}» отклонено.\nПричина: {text}",
                    )
                except Exception:
                    logger.exception("Не удалось уведомить продавца")
        fsm.set_state(user_id, S.IDLE)
        if ch_id:
            await _show_next(user_id, api, msg_id, ch_id)
        return
