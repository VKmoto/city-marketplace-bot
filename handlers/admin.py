"""
Роль «Администратор». Полный доступ: модерация, статистика, каналы,
категории, модераторы, настройки.
"""
import logging
from typing import Optional

from config import ADMIN_USER_ID
from max_api import MaxAPI
from models import (
    is_admin,
    get_root_categories,
    get_subcategories,
    add_category,
    rename_category,
    delete_category,
    get_any_pending_listing,
    get_pending_count_all,
    get_all_channels_for_admin,
    add_channel,
    update_channel_title,
    deactivate_channel,
    assign_moderator,
    list_moderators,
    remove_moderator,
    get_stats_global,
    get_listing_photos,
    approve_listing_in_channel,
    reject_listing_in_channel,
    set_listing_message_id,
    get_listing,
)
from keyboards import (
    kb_admin_menu,
    kb_moderation,
    kb_stats,
    kb_categories_admin,
    kb_category_card,
    kb_channels_admin,
    kb_channel_card,
    kb_moderators_admin,
    kb_moderator_card,
    kb_settings,
    kb_back,
    inline_kb,
    kb_channel_header,
)
from utils import fsm
from utils.fsm import S

logger = logging.getLogger("bot.admin")


def _extract_message_id(resp: Optional[dict]) -> Optional[int]:
    if not isinstance(resp, dict):
        return None
    msg = resp.get("message")
    raw = msg.get("message_id") if isinstance(msg, dict) else resp.get("message_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _photos_to_attachments(photo_ids):
    return [{"type": "image", "payload": {"photo_id": p}} for p in photo_ids]


def _fmt_price(price) -> str:
    if price in (0, None):
        return "Бесплатно"
    try:
        return f"{int(price)} ₽" if float(price).is_integer() else f"{price} ₽"
    except (TypeError, ValueError):
        return str(price)


def _fmt_listing_card(listing: dict, photos_count: int = 0) -> str:
    text = (
        f"📦 {listing['title']}\n"
        f"💰 {_fmt_price(listing.get('price'))}\n"
    )
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}\n"
    text += f"👤  seller_id: {listing['seller_id']}\n"
    if photos_count:
        text += f"📷 Фото: {photos_count}"
    return text


async def _send_new(user_id: int, api: MaxAPI, text: str, keyboard: Optional[dict] = None) -> Optional[int]:
    att = [keyboard] if keyboard else None
    resp = await api.send_message(user_id=user_id, text=text, attachments=att)
    return _extract_message_id(resp)


async def _edit(msg_id: Optional[int], api: MaxAPI, text: str, keyboard: Optional[dict] = None) -> None:
    if msg_id is None:
        return
    att = [keyboard] if keyboard else None
    await api.update_message(msg_id, text, attachments=att)


# ==================== Обработка callback ====================

async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    if not is_admin(user_id) and user_id != ADMIN_USER_ID:
        logger.warning("Попытка входа в админку без прав: %s", user_id)
        return

    state, data, fsm_msg_id = fsm.get_state(user_id)

    # === ВХОД ===
    if payload == "admin_open":
        msg_id = await _send_new(user_id, api, "👑  Админ-панель", kb_admin_menu())
        if msg_id:
            fsm.set_msg_id(user_id, msg_id)
        return

    if payload == "admin_menu":
        await _edit(fsm_msg_id, api, "👑  Админ-панель", kb_admin_menu())
        return

    # === МОДЕРАЦИЯ ===
    if payload == "admin_mod":
        await _show_next_for_moderation(user_id, api, fsm_msg_id)
        return

    if payload == "mod_approve":
        await _approve_current(user_id, api, fsm_msg_id)
        return

    if payload == "mod_reject":
        await _ask_reject_reason(user_id, api, fsm_msg_id)
        return

    # === СТАТИСТИКА ===
    if payload in ("admin_stats", "stats_week", "stats_cats", "stats_channels"):
        await _render_stats(user_id, api, fsm_msg_id)
        return

    # === КАНАЛЫ ===
    if payload == "admin_channels":
        await _render_channels(user_id, api, fsm_msg_id)
        return

    if payload == "admin_ch_add":
        fsm.set_state(user_id, S.ADMIN_CH_ADD_ID)
        await _edit(fsm_msg_id, api, "Пришли chat_id канала (число):", kb_back())
        return

    if payload.startswith("admin_ch_open:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_channel_card(user_id, api, fsm_msg_id, ch_id)
        return

    if payload.startswith("admin_ch_toggle:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        from models import get_channel, set_channel_paused
        ch = get_channel(ch_id)
        if ch:
            set_channel_paused(ch_id, not ch["is_paused"])
            await _render_channel_card(user_id, api, fsm_msg_id, ch_id)
        return

    if payload.startswith("admin_ch_ren:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.set_state(user_id, S.ADMIN_CH_RENAME)
        fsm.update_data(user_id, channel_id=ch_id)
        await _edit(fsm_msg_id, api, "Введи новое название канала:", kb_back())
        return

    if payload.startswith("admin_ch_del:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        deactivate_channel(ch_id)
        await _render_channels(user_id, api, fsm_msg_id)
        return

    # === КАТЕГОРИИ ===
    if payload == "admin_cats":
        await _render_categories(user_id, api, fsm_msg_id)
        return

    if payload == "admin_cat_add":
        fsm.set_state(user_id, S.ADMIN_CAT_ADD)
        await _edit(fsm_msg_id, api, "Введи название новой категории:", kb_back())
        return

    if payload.startswith("admin_cat_open:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_category_card(user_id, api, fsm_msg_id, cat_id)
        return

    if payload.startswith("admin_cat_sub:"):
        try:
            parent_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.set_state(user_id, S.ADMIN_CAT_ADD)
        fsm.update_data(user_id, parent_id=parent_id)
        await _edit(fsm_msg_id, api, "Введи название новой подкатегории:", kb_back())
        return

    if payload.startswith("admin_cat_ren:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.set_state(user_id, S.ADMIN_CAT_RENAME)
        fsm.update_data(user_id, category_id=cat_id)
        await _edit(fsm_msg_id, api, "Введи новое название категории:", kb_back())
        return

    if payload.startswith("admin_cat_del:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        ok = delete_category(cat_id)
        if not ok:
            await _edit(
                fsm_msg_id, api,
                "❌ Нельзя удалить категорию, в которой есть объявления.",
                kb_category_card(cat_id),
            )
            return
        await _render_categories(user_id, api, fsm_msg_id)
        return

    # === МОДЕРАТОРЫ ===
    if payload == "admin_mods":
        await _render_moderators(user_id, api, fsm_msg_id)
        return

    if payload == "admin_mod_add":
        fsm.set_state(user_id, S.ADMIN_MOD_ADD_ID)
        await _edit(fsm_msg_id, api, "Пришли user_id нового модератора:", kb_back())
        return

    if payload.startswith("admin_mod_assign:"):
        parts = payload.split(":")
        try:
            uid = int(parts[1])
            ch = int(parts[2])
        except (IndexError, ValueError):
            return
        assign_moderator(uid, ch)
        fsm.set_state(user_id, S.IDLE)
        try:
            channels = get_all_channels_for_admin()
            chan_title = next((c["title"] for c in channels if c["channel_id"] == ch), str(ch))
            await api.send_message(
                user_id=uid,
                text=(
                    f"🛡 Ты назначен модератором канала «{chan_title}».\n\n"
                    f"Открой панель модератора по кнопке ниже."
                ),
                attachments=[inline_kb([[("🛡 Открыть панель", "mod_open")]])],
            )
        except Exception:
            logger.exception("Не удалось уведомить модератора %s", uid)
        await _render_moderators(user_id, api, fsm_msg_id)
        return

    if payload.startswith("admin_mod_open:"):
        parts = payload.split(":")
        try:
            uid = int(parts[1])
            ch = int(parts[2])
        except (IndexError, ValueError):
            return
        await _edit(fsm_msg_id, api, f"Модератор {uid} → канал {ch}", kb_moderator_card(uid, ch))
        return

    if payload.startswith("admin_mod_del:"):
        parts = payload.split(":")
        try:
            uid = int(parts[1])
            ch = int(parts[2])
        except (IndexError, ValueError):
            return
        remove_moderator(uid, ch)
        await _render_moderators(user_id, api, fsm_msg_id)
        return

    # === НАСТРОЙКИ ===
    if payload == "admin_settings":
        await _edit(fsm_msg_id, api, "⚙️  Настройки.", kb_settings())
        return

    if payload == "admin_set_summary":
        await _edit(fsm_msg_id, api, "Настройка сводки фиксирована (раз в час).", kb_settings())
        return


# ==================== Экраны ====================

async def _show_next_for_moderation(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    listing = get_any_pending_listing()
    if not listing:
        await _edit(msg_id, api, "Очередь пуста. Отдыхай! ☕", kb_admin_menu())
        return
    photos = get_listing_photos(listing["listing_id"])
    text = _fmt_listing_card(listing, len(photos))
    attachments = _photos_to_attachments(photos) + [kb_moderation()]
    fsm.update_data(
        user_id,
        current_listing_id=listing["listing_id"],
        current_channel_id=listing["channel_id"],
    )
    fsm.set_state(user_id, "admin_moderating")
    if msg_id:
        await api.update_message(msg_id, text, attachments=attachments)


async def _approve_current(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    _, data, _ = fsm.get_state(user_id)
    listing_id = data.get("current_listing_id")
    channel_id = data.get("current_channel_id")
    if not listing_id or not channel_id:
        await _show_next_for_moderation(user_id, api, msg_id)
        return

    listing = get_listing(listing_id)
    if not listing:
        await _show_next_for_moderation(user_id, api, msg_id)
        return

    photos = get_listing_photos(listing_id)
    text = (
        f"📦 {listing['title']}\n"
        f"💰 {_fmt_price(listing.get('price'))}\n"
    )
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}"

    kb = inline_kb([[("💬  Связаться с продавцом", f"contact:{listing_id}")]])
    attachments = _photos_to_attachments(photos) + [kb]

    resp = await api.send_message(chat_id=channel_id, text=text, attachments=attachments)
    channel_msg_id = _extract_message_id(resp)
    if channel_msg_id:
        set_listing_message_id(listing_id, channel_id, channel_msg_id)

    approve_listing_in_channel(listing_id, channel_id, user_id)

    try:
        await api.send_message(
            user_id=listing["seller_id"],
            text=f"✅ Твоё объявление «{listing['title']}» одобрено и опубликовано.",
        )
    except Exception:
        logger.exception("Не удалось уведомить продавца %s", listing["seller_id"])
    await _show_next_for_moderation(user_id, api, msg_id)


async def _ask_reject_reason(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    fsm.set_state(user_id, S.MOD_REJECT_REASON)
    await _edit(
        msg_id, api,
        "Напиши причину отклонения. Она будет отправлена продавцу.",
        kb_back(),
    )


async def _render_stats(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    stats = get_stats_global()
    text = (
        f"📊  Статистика (общая):\n\n"
        f"⏳ На модерации: {stats['pending']}\n"
        f"🟢  Активных: {stats['active']}\n"
        f"🔴  Продано: {stats['sold']}\n"
        f"⚫ Отклонено: {stats['rejected']}\n"
        f"🗑 Удалено: {stats['deleted']}\n\n"
        f"📢  Каналов: {stats['channels']}\n"
        f"👥  Пользователей: {stats['users']}"
    )
    await _edit(msg_id, api, text, kb_stats())


async def _render_channels(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    channels = get_all_channels_for_admin()
    if not channels:
        await _edit(msg_id, api, "Каналов пока нет.", kb_channels_admin([]))
        return
    await _edit(msg_id, api, f"📢  Каналы ({len(channels)}):", kb_channels_admin(channels))


async def _render_channel_card(user_id: int, api: MaxAPI, msg_id: Optional[int], channel_id: int) -> None:
    from models import get_channel
    ch = get_channel(channel_id)
    if not ch:
        await _render_channels(user_id, api, msg_id)
        return
    status = "⏸ Пауза" if ch["is_paused"] else "🟢  Активен"
    text = (
        f"📢  {ch['title']}\n"
        f"🌍 Город: {ch['city']}\n"
        f"📊  Статус: {status}\n"
        f"🆔  chat_id: {ch['channel_id']}"
    )
    if ch.get("pause_reason"):
        text += f"\n💬  Причина паузы: {ch['pause_reason']}"
    await _edit(msg_id, api, text, kb_channel_card(channel_id, ch["is_paused"]))


async def _render_categories(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    cats = get_root_categories()
    await _edit(msg_id, api, f"🗂 Категории ({len(cats)}):", kb_categories_admin(cats))


async def _render_category_card(user_id: int, api: MaxAPI, msg_id: Optional[int], category_id: int) -> None:
    subs = get_subcategories(category_id)
    text = f"Категория #{category_id}.\nПодкатегорий: {len(subs)}"
    await _edit(msg_id, api, text, kb_category_card(category_id))


async def _render_moderators(user_id: int, api: MaxAPI, msg_id: Optional[int]) -> None:
    mods = list_moderators()
    await _edit(msg_id, api, f"👤  Модераторы ({len(mods)}):", kb_moderators_admin(mods))


# ==================== Обработка текста (FSM) ====================

async def on_message(message: dict, api: MaxAPI) -> None:
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return
    if not is_admin(user_id) and user_id != ADMIN_USER_ID:
        return

    state, data, msg_id = fsm.get_state(user_id)
    body = message.get("body") or {}
    text = (body.get("text") or "").strip()

    if state == S.ADMIN_CAT_ADD:
        if len(text) < 2:
            await _edit(msg_id, api, "❌ Слишком короткое название. Ещё раз:", kb_back())
            return
        parent_id = data.get("parent_id")
        add_category(text, parent_id=parent_id)
        fsm.set_state(user_id, S.IDLE)
        if parent_id:
            await _render_category_card(user_id, api, msg_id, parent_id)
        else:
            await _render_categories(user_id, api, msg_id)
        return

    if state == S.ADMIN_CAT_RENAME:
        if len(text) < 2:
            await _edit(msg_id, api, "❌ Слишком короткое название. Ещё раз:", kb_back())
            return
        cat_id = data.get("category_id")
        if cat_id:
            rename_category(cat_id, text)
        fsm.set_state(user_id, S.IDLE)
        await _render_categories(user_id, api, msg_id)
        return

    if state == S.ADMIN_CH_ADD_ID:
        try:
            ch_id = int(text.strip())
        except ValueError:
            await _edit(msg_id, api, "❌ chat_id должен быть числом. Ещё раз:", kb_back())
            return
        fsm.update_data(user_id, new_channel_id=ch_id)
        fsm.set_state(user_id, S.ADMIN_CH_ADD_CITY)
        await _edit(msg_id, api, "Теперь введи название города для этого канала:", kb_back())
        return

    if state == S.ADMIN_CH_ADD_CITY:
        ch_id = data.get("new_channel_id")
        if not ch_id:
            fsm.set_state(user_id, S.IDLE)
            await _render_channels(user_id, api, msg_id)
            return
        add_channel(ch_id, text, text)
        # Публикуем шапку в канал
        from keyboards import kb_channel_header
        try:
            resp = await api.publish_channel_header(ch_id, kb_channel_header())
            if isinstance(resp, dict) and "error" in resp:
                await api.send_message(
                    user_id=user_id,
                    text=(
                        f"⚠️  Канал добавлен, но опубликовать шапку не удалось.\n"
                        f"Проверь, что бот — админ канала {ch_id}.\n"
                        f"Ошибка: {resp.get('error')}"
                    ),
                )
            else:
                # --- АВТОМАТИЧЕСКОЕ ЗАКРЕПЛЕНИЕ ---
                header_msg_id = None
                if isinstance(resp, dict):
                    msg_obj = resp.get("message")
                    if isinstance(msg_obj, dict):
                        header_msg_id = msg_obj.get("body", {}).get("mid") or msg_obj.get("message_id")
            
                if header_msg_id:
                    pin_resp = await api.pin_message(ch_id, str(header_msg_id), notify=False)
                    if isinstance(pin_resp, dict) and pin_resp.get("success"):
                        await api.send_message(
                            user_id=user_id,
                            text=f"✅ Канал «{text}» добавлен. Шапка опубликована и закреплена.",
                        )
                    else:
                        await api.send_message(
                            user_id=user_id,
                            text=(
                                f"✅ Канал «{text}» добавлен. Шапка опубликована, но закрепить не удалось.\n"
                                f"Проверь права бота в канале."
                            ),
                        )
                else:
                    await api.send_message(
                        user_id=user_id,
                        text=f"✅ Канал «{text}» добавлен. Шапку нужно закрепить вручную.",
                    )
        except Exception:
            logger.exception("Ошибка публикации/закрепа шапки в канал %s", ch_id)
        fsm.set_state(user_id, S.IDLE)
        await _render_channels(user_id, api, msg_id)
        return

    if state == S.ADMIN_CH_RENAME:
        if len(text) < 2:
            await _edit(msg_id, api, "❌ Слишком короткое. Ещё раз:", kb_back())
            return
        ch_id = data.get("channel_id")
        if ch_id:
            update_channel_title(ch_id, text)
        fsm.set_state(user_id, S.IDLE)
        await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if state == S.ADMIN_MOD_ADD_ID:
        try:
            new_mod = int(text.strip())
        except ValueError:
            await _edit(msg_id, api, "❌ user_id должен быть числом. Ещё раз:", kb_back())
            return
        fsm.update_data(user_id, new_moderator_id=new_mod)
        fsm.set_state(user_id, S.ADMIN_MOD_ADD_CHANNEL)
        channels = get_all_channels_for_admin()
        rows = [[(c["title"], f"admin_mod_assign:{new_mod}:{c['channel_id']}")] for c in channels]
        rows.append([("⬅️  Отмена", "admin_mods")])
        await _edit(msg_id, api, "Выбери канал для модератора:", inline_kb(rows))
        return

    if state == S.MOD_REJECT_REASON:
        if len(text) < 3:
            await _edit(msg_id, api, "❌ Слишком короткая причина. Ещё раз:", kb_back())
            return
        listing_id = data.get("current_listing_id")
        channel_id = data.get("current_channel_id")
        if listing_id and channel_id:
            listing = get_listing(listing_id)
            reject_listing_in_channel(listing_id, channel_id, text, user_id)
            if listing:
                try:
                    await api.send_message(
                        user_id=listing["seller_id"],
                        text=f"❌ Твоё объявление «{listing['title']}» отклонено.\nПричина: {text}",
                    )
                except Exception:
                    logger.exception("Не удалось уведомить продавца")
        fsm.set_state(user_id, "admin_moderating")
        await _show_next_for_moderation(user_id, api, msg_id)
        return