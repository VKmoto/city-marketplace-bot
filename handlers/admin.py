"""
Роль «Администратор». Полный доступ: модерация, статистика, каналы,
категории, модераторы, настройки.
"""
import logging
from decimal import Decimal
from typing import Optional

from config import ADMIN_USER_ID, MAX_CATEGORY_LEVELS, WEBHOOK_URL
from max_api import MaxAPI
from models import (
    is_admin,
    resolve_user_reference,
    get_root_categories,
    get_subcategories,
    get_category_path,
    add_category,
    rename_category,
    delete_category,
    get_any_pending_listing,
    get_pending_count_all,
    get_all_channels_for_admin,
    add_channel,
    set_channel_link,
    set_channel_owner,
    get_channel,
    update_channel_title,
    rename_channel_city,
    channel_header_text,
    set_channel_header_text,
    set_channel_header_mid,
    deactivate_channel,
    set_channel_paused,
    assign_moderator,
    list_moderators,
    remove_moderator,
    get_audit_log,
    log_action,
    set_mute,
    clear_mute,
    is_muted,
    get_new_reports,
    get_report,
    mark_listing_reports_reviewed,
    restore_listing,
    pause_seller_listings,
    delete_listing,
    is_user_blocked,
    set_user_blocked,
    get_user,
    get_user_profile_link,
    get_hourly_summary,
    set_hourly_summary,
    delete_user_data,
    clear_user_consent,
    list_recent_users,
    count_users,
    list_pending_payments,
    get_payments_log,
    count_payments,
    get_payment,
    mark_payment_succeeded,
    mark_payment_cancelled,
    activate_promotion,
    list_channel_accruals,
    get_channel_accrual,
    create_channel_payout,
    list_channel_payouts,
    set_channel_owner_share,
    set_channel_owner_tax,
    payout_breakdown,
    set_listing_channel_status,
    get_stats_global,
    get_stats_for_channel,
    get_listing_photos,
    approve_listing_in_channel,
    release_listing_claim,
    claim_listing_for_channel,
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
    kb_owner_picker,
    kb_user_picker,
    kb_moderators_admin,
    kb_moderator_card,
    kb_settings,
    kb_mute_settings,
    kb_reports,
    kb_report_card,
    kb_user_card,
    kb_user_picker,
    kb_payments,
    kb_payment_card,
    kb_payout_channels,
    kb_payout_card,
    kb_payout_history,
    kb_placement_prices,
    kb_listing_post,
    kb_back,
    inline_kb,
    kb_channel_header,
)
from utils import fsm
from utils import audit
from utils import notify
from utils import timefmt
from utils.fsm import S
from utils.validation import clean_text
from utils.payout_text import owner_formula_text as _owner_formula_text
from utils.common import (
    bot_deep_link,
    extract_message_id,    extract_phone,
    extract_profile_link,
    fmt_price,
    fmt_money,
    listing_card_text,
    listing_post,
    photos_to_attachments,
    seller_profile_link,
    send_new,
    edit,
    render,
    breadcrumb,
)

logger = logging.getLogger("bot.admin")

ADMIN_CRUMB = "👑 Админ-панель"

USER_NOT_FOUND = (
    "❌ Не нашёл такого пользователя.\n\n"
    "Пришли id числом или @username. Если человек ещё не писал боту, "
    "попроси его нажать «Начать» — тогда бот узнает его id сам."
)


def _resolve_user(text: str) -> Optional[int]:
    """id числом или @username → user_id (None, если не нашли)."""
    try:
        return resolve_user_reference(text)
    except Exception:
        logger.exception("Не удалось найти пользователя по «%s»", text)
        return None


def _fmt_listing_card(listing: dict, photos_count: int = 0) -> str:
    return listing_card_text(listing, photos_count, show_seller_id=True)


# ==================== Вспомогательные экраны ====================

async def _warn_and_panel(user_id: int, api: MaxAPI, msg_id: Optional[str], warning: str) -> None:
    """Плашка с информацией + админ-панель с кнопками (единый образец)."""
    from handlers import menu as menu_handler

    await menu_handler.notify_and_render(
        user_id, api, msg_id, warning, "👑  Админ-панель", kb_admin_menu()
    )


async def _show_next_for_moderation(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    listing = get_any_pending_listing()
    if not listing:
        fsm.update_data(user_id, current_listing_id=None, current_channel_id=None)
        fsm.set_state(user_id, S.IDLE)
        await _warn_and_panel(user_id, api, msg_id, "📋 Модерация\n\nОчередь пуста. Отдыхай! ☕")
        return
    photos = get_listing_photos(listing["listing_id"])
    text = f"{breadcrumb(ADMIN_CRUMB, '📋 Модерация')}\n\n" + _fmt_listing_card(listing, len(photos))
    attachments = photos_to_attachments(photos) + [
        kb_moderation(
            approve_payload="admin_mod_approve",
            reject_payload="admin_mod_reject",
        )
    ]
    fsm.update_data(
        user_id,
        current_listing_id=listing["listing_id"],
        current_channel_id=listing["channel_id"],
    )
    fsm.set_state(user_id, "admin_moderating")
    if msg_id:
        await api.update_message(msg_id, text, attachments=attachments)


async def _render_stats(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    stats = get_stats_global()
    text = (
        f"{breadcrumb(ADMIN_CRUMB, '📊 Статистика')}\n\n"
        f"⏳ На модерации: {stats['pending']}\n"
        f"🟢  Активных: {stats['active']}\n"
        f"🔴  Продано: {stats['sold']}\n"
        f"⚫ Отклонено: {stats['rejected']}\n"
        f"🗑 Удалено: {stats['deleted']}\n\n"
        f"📢  Каналов: {stats['channels']}\n"
        f"👥  Пользователей: {stats['users']}"
    )
    await edit(msg_id, api, text, kb_stats())


async def _render_owner_picker(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """Выбор владельца канала из списка последних подключившихся.

    В MAX у людей нет ника, а user_id в личном чате не посмотреть — вводить его руками
    почти невозможно. Поэтому показываем тех, кто первым написал боту: владелец канала
    почти всегда среди них.
    """
    ch = get_channel(channel_id)
    if not ch:
        await _render_channels(user_id, api, msg_id)
        return
    limit = 10
    users = list_recent_users(limit)
    total = count_users()
    owner_id = ch.get("owner_user_id")

    text = (
        f"{breadcrumb(ADMIN_CRUMB, '📢 Каналы', ch['title'])}\n\n"
        "Кто владелец канала? Выбери из последних подключившихся.\n"
    )
    if users:
        text += f"Показаны {len(users)} из {total}.\n"
    else:
        text += "Пока никто не писал боту — попроси владельца нажать «Начать»."
    if owner_id:
        owner = get_user(owner_id) or {}
        name = owner.get("username") or owner_id
        text += f"\nСейчас владелец: {name}"
    text += (
        "\n\nВладелец получает все права модератора и назначает своих модераторов."
        "\nЕсли нужного человека нет в списке — попроси его нажать «Начать» в профиле"
        " бота: он появится здесь первым."
    )
    await edit(
        msg_id, api, text,
        kb_owner_picker(users, channel_id, has_owner=bool(owner_id)),
    )


async def _assign_owner(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int, owner_id: Optional[int]
) -> None:
    """Назначает или снимает владельца канала (журнал + уведомление новому владельцу)."""
    ch = get_channel(channel_id)
    if not ch:
        await _render_channels(user_id, api, msg_id)
        return
    set_channel_owner(channel_id, owner_id)
    log_action(
        user_id, audit.ACTION_OWNER_SET, "channel", channel_id, channel_id,
        details=f"владелец: {owner_id}" if owner_id else "владелец снят",
    )
    if owner_id:
        delivered = await _notify_new_owner(api, owner_id, channel_id)
        if not delivered:
            # Человек мог ни разу не открывать бота — MAX не даёт ему писать.
            await notify.send_warning(
                api, user_id,
                f"⚠️ Владелец назначен, но сообщение ему не ушло.\n\n"
                f"Чаще всего это значит, что человек ещё не открывал бота: попросите "
                f"его нажать «Начать» в профиле бота, и назначьте владельцем снова "
                f"(или просто попросите открыть меню — кнопка панели появится сама).",
            )
    await _render_channel_card(user_id, api, msg_id, channel_id)


async def _render_channels(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    channels = get_all_channels_for_admin()
    if not channels:
        await edit(
            msg_id, api, f"{breadcrumb(ADMIN_CRUMB, '📢 Каналы')}\nКаналов пока нет.",
            kb_channels_admin([]),
        )
        return
    await edit(
        msg_id, api,
        f"{breadcrumb(ADMIN_CRUMB, '📢 Каналы')} ({len(channels)}):",
        kb_channels_admin(channels),
    )


async def _apply_channel_header(api: MaxAPI, channel_id: int) -> bool:
    """Пишет текст шапки в канал: правит закреплённое сообщение или публикует новое.

    false — записать не удалось (бот не админ, канал недоступен). Тогда текст
    всё равно сохранён и применится при следующем обновлении шапки.
    """
    ch = get_channel(channel_id) or {}
    header_text = channel_header_text(ch)
    bot_url = ""
    try:
        bot_url = bot_deep_link(await api.get_username(), f"ch_{channel_id}")
    except Exception:
        logger.exception("Не удалось получить ссылку на бота для шапки %s", channel_id)
    header_mid = str(ch.get("header_mid") or "")
    try:
        if header_mid:
            resp = await api.update_message(
                header_mid, header_text, attachments=[kb_channel_header(bot_url)]
            )
            return isinstance(resp, dict) and "error" not in resp
        resp = await api.publish_channel_header(
            channel_id, kb_channel_header(bot_url), text=header_text
        )
        if isinstance(resp, dict) and "error" in resp:
            return False
        mid = extract_message_id(resp)
        if not mid:
            return False
        set_channel_header_mid(channel_id, mid)
        await api.pin_message(channel_id, mid, notify=False)
        return True
    except Exception:
        logger.exception("Не удалось применить текст шапки в канале %s", channel_id)
        return False


async def _render_channel_card(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int, note: str = ""
) -> None:
    ch = get_channel(channel_id)
    if not ch:
        await _render_channels(user_id, api, msg_id)
        return
    status = "⏸ Пауза" if ch["is_paused"] else "🟢  Активен"
    # Тип канала: у приватного нет публичной ссылки, подписаться можно только
    # по приглашению — владельцу полезно видеть это в карточке.
    visibility = ch.get("is_public")
    if visibility is True:
        visibility_line = "🌐 Публичный канал"
    elif visibility is False:
        visibility_line = "🔒 Приватный канал (по ссылке-приглашению)"
    else:
        visibility_line = "🌐 Тип канала: ещё не определён (обновится при старте)"
    owner_id = ch.get("owner_user_id")
    if owner_id:
        owner = get_user(owner_id) or {}
        owner_name = owner.get("username") or owner_id
        owner_line = f"👑 Владелец: {owner_name}"
    else:
        owner_line = "👑 Владелец не назначен"
    text = (
        f"{breadcrumb(ADMIN_CRUMB, '📢 Каналы', ch['city'])}\n\n"
        f"🌍 Название в системе: {ch['city']}\n"
        f"📣 Канал в MAX: {ch['title']}\n"
        f"📊  Статус: {status}\n"
        f"{visibility_line}\n"
        f"{owner_line}\n"
        f"🆔  chat_id: {ch['channel_id']}"
    )
    header_custom = bool((ch.get("header_text") or "").strip())
    text += f"\n📝  Шапка: {'свой текст' if header_custom else 'стандартная'}"
    if note:
        text += f"\n\n{note}"
    if ch.get("pause_reason"):
        text += f"\n💬  Причина паузы: {ch['pause_reason']}"
    if not ch.get("link"):
        text += ("\n⚠️  Ссылка канала не получена — кнопка «Вернуться в канал» "
                 "у людей не появится.")
    await edit(msg_id, api, text, kb_channel_card(channel_id, ch["is_paused"]))


async def _render_categories(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    cats = get_root_categories()
    text = f"{breadcrumb(ADMIN_CRUMB, '🗂 Категории')} ({len(cats)}):"
    if cats:
        text += "\nНажми на категорию — увидишь её подкатегории."
    await edit(msg_id, api, text, kb_categories_admin(cats))


async def _render_category_card(user_id: int, api: MaxAPI, msg_id: Optional[str], category_id: int) -> None:
    """Карточка узла дерева: путь, подкатегории этого уровня и действия."""
    path = get_category_path(category_id)
    if not path:
        await _render_categories(user_id, api, msg_id)
        return

    subs = get_subcategories(category_id)
    level = len(path)
    node_path = " → ".join(node["name"] for node in path)

    text = (
        f"{breadcrumb(ADMIN_CRUMB, '🗂 Категории')}\n"
        f"🗂  {node_path}\nУровень {level} из {MAX_CATEGORY_LEVELS}.\n"
    )
    if subs:
        text += f"\nПодкатегории ({len(subs)}):"
        for sub in subs:
            name = f"{sub['emoji']} {sub['name']}" if sub.get("emoji") else sub["name"]
            text += f"\n•  {name}"
    elif level < MAX_CATEGORY_LEVELS:
        text += "\nПодкатегорий пока нет — можно добавить."
    else:
        text += "\nЭто последний уровень: объявления крепятся сюда."

    parent_id = path[-2]["category_id"] if level > 1 else None
    await edit(msg_id, api, text, kb_category_card(category_id, subs, level, parent_id))


async def _render_moderator_picker(
    user_id: int, api: MaxAPI, msg_id: Optional[str]
) -> None:
    """Выбор нового модератора из последних подключившихся (по той же причине, что и владельца).

    `user_id` в MAX не посмотреть в личном чате, поэтому просить его текстом —
    тупик. Список даёт выбор в одно нажатие; ручной ввод остаётся отдельной кнопкой.
    """
    limit = 10
    users = list_recent_users(limit)
    total = count_users()
    text = (
        f"{breadcrumb(ADMIN_CRUMB, '👤 Модераторы')}\n\n"
        "Кто новый модератор? Выбери из последних подключившихся.\n"
    )
    if users:
        text += f"Показаны {len(users)} из {total}.\n"
    else:
        text += "Пока никто не писал боту — попроси человека нажать «Начать».\n"
    text += (
        "\nПосле выбора нужно указать канал. Модератор увидит объявления только "
        "этого канала."
    )
    await edit(
        msg_id, api, text,
        kb_user_picker(users, "admin_mod_pick", "admin_mod_add_manual", "admin_mods"),
    )


async def _render_moderator_channel_choice(
    user_id: int, api: MaxAPI, msg_id: Optional[str], mod_id: int
) -> None:
    """Второй шаг назначения: к какому каналу привязать модератора."""
    fsm.update_data(user_id, new_moderator_id=mod_id)
    channels = get_all_channels_for_admin()
    rows = [[(c["title"], f"admin_mod_assign:{mod_id}:{c['channel_id']}")] for c in channels]
    rows.append([("⬅️  Отмена", "admin_mods")])
    person = get_user(mod_id) or {}
    who = person.get("username") or mod_id
    await edit(msg_id, api, f"Выбери канал для модератора «{who}»:", inline_kb(rows))
    # Кнопки сработают и без FSM, поэтому выходим в IDLE сразу
    fsm.set_state(user_id, S.IDLE)


async def _render_moderators(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    mods = list_moderators()
    await edit(
        msg_id, api,
        f"{breadcrumb(ADMIN_CRUMB, '👤 Модераторы')} ({len(mods)}):",
        kb_moderators_admin(mods),
    )


async def _notify_seller_approved(api: MaxAPI, listing: dict) -> None:
    # Уведомление без действий — эфемерная плашка: исчезнет при следующем нажатии
    await notify.send_warning(
        api, listing["seller_id"],
        f"✅ Твоё объявление «{listing['title']}» одобрено и опубликовано.",
    )


async def _notify_seller_rejected(api: MaxAPI, listing: dict, reason: str) -> None:
    await notify.send_warning(
        api, listing["seller_id"],
        f"❌ Твоё объявление «{listing['title']}» отклонено.\nПричина: {reason}",
    )


# ==================== Обработка callback ====================

async def offer_new_channel(
    api: MaxAPI, chat_id: int, title: str, is_channel: bool = True
) -> None:
    """Предлагает админу добавить канал одной кнопкой (chat_id пришёл из события)."""
    label = title or str(chat_id)
    kind = "канал" if is_channel else "чат"
    await notify.send_service(
        api, ADMIN_USER_ID,
        f"➕ Бот добавлен в {kind} «{label}».\n\n"
        "Добавить этот канал как город в каталоге? Название города введёшь следующим шагом.",
        keyboard=inline_kb([
            [("➕ Добавить канал", f"admin_ch_from_add:{chat_id}")],
            [("Позже", "dismiss")],
        ]),
    )


def _listing_post_keyboard(
    listing: dict, submit_link: str = "", similar_link: str = ""
) -> dict:
    """Клавиатура поста в канале (реализация — в `keyboards.kb_listing_post`).

    Оставлена как обёртка: публикацией пользуются модератор, админ и оплата, поэтому
    клавиатура переехала в keyboards, а имя сохранено для прежних вызовов.
    """
    return kb_listing_post(listing, submit_link, similar_link)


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
    msg_id = fsm_msg_id

    # === Универсальный back: отмена ввода / возврат по контексту ===
    if payload == "back":
        fsm.set_state(user_id, S.IDLE)
        if state == S.ADMIN_REJECT_REASON:
            await _show_next_for_moderation(user_id, api, msg_id)
        elif state in (S.ADMIN_CH_ADD_ID, S.ADMIN_CH_ADD_CITY, S.ADMIN_CH_RENAME,
                       S.ADMIN_CH_HEADER, S.ADMIN_CH_OWNER):
            ch_id = data.get("channel_id")
            if ch_id:
                await _render_channel_card(user_id, api, msg_id, ch_id)
            else:
                await _render_channels(user_id, api, msg_id)
        elif state in (S.ADMIN_CAT_ADD, S.ADMIN_CAT_RENAME):
            if data.get("parent_id"):
                await _render_category_card(user_id, api, msg_id, data["parent_id"])
            else:
                await _render_categories(user_id, api, msg_id)
        else:
            await edit(msg_id, api, "👑  Админ-панель", kb_admin_menu())
        return

    # === ВХОД ===
    if payload in ("admin_open", "admin_menu"):
        # Панель — это тот же живой экран: из меню она заменяет его, «В главное меню»
        # возвращает меню в то же сообщение, копии не появляются.
        await render(user_id, api, msg_id, "👑  Админ-панель", kb_admin_menu())
        return

    # === МОДЕРАЦИЯ ===
    if payload == "admin_mod":
        await _show_next_for_moderation(user_id, api, msg_id)
        return

    if payload in ("admin_mod_approve", "admin_mod_reject"):
        # Префикс admin_ важен: payload-ы mod_approve/mod_reject роутер отдаёт модератору канала.
        if payload == "admin_mod_approve":
            await _approve_current(user_id, api, msg_id)
        else:
            fsm.set_state(user_id, S.ADMIN_REJECT_REASON)
            await edit(
                msg_id, api,
                "Напиши причину отклонения. Она будет отправлена продавцу.",
                kb_back(),
            )
        return

    # === СТАТИСТИКА ===
    if payload in ("admin_stats", "stats_week", "stats_cats", "stats_channels"):
        await _render_stats(user_id, api, msg_id)
        return

    # === КАНАЛЫ ===
    if payload == "admin_channels":
        await _render_channels(user_id, api, msg_id)
        return

    if payload.startswith("admin_ch_from_add:"):
        # Канал добавлен через событие bot_added — остаётся ввести только город
        chat_id = _int_tail(payload)
        if chat_id is None:
            return
        fsm.update_data(user_id, new_channel_id=chat_id)
        fsm.set_state(user_id, S.ADMIN_CH_ADD_CITY)
        await edit(msg_id, api, "Введи название города для этого канала:", kb_back())
        return

    if payload == "admin_ch_add":
        fsm.set_state(user_id, S.ADMIN_CH_ADD_ID)
        await edit(msg_id, api, "Пришли chat_id канала (число):", kb_back())
        return

    if payload.startswith("admin_ch_open:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if payload.startswith("admin_ch_toggle:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        from models import get_channel, set_channel_paused
        ch = get_channel(ch_id)
        if ch:
            paused = not ch["is_paused"]
            set_channel_paused(ch_id, paused)
            log_action(
                user_id,
                audit.ACTION_CHANNEL_PAUSE if paused else audit.ACTION_CHANNEL_UNPAUSE,
                "channel", ch_id, ch_id,
            )
            await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if payload.startswith("admin_ch_header:"):
        # Кнопка убрана из карточки канала: шапка публикуется при добавлении канала
        return

    if payload.startswith("admin_ch_header:"):
        ch_id = _int_tail(payload)
        if ch_id is None:
            return
        ch = get_channel(ch_id) or {}
        fsm.set_state(user_id, S.ADMIN_CH_HEADER)
        fsm.update_data(user_id, channel_id=ch_id)
        current = ch.get("header_text") or ""
        hint = (
            "Сейчас стоит твой текст:\n\n" + current
            if current
            else "Сейчас стоит стандартный текст."
        )
        await edit(
            msg_id, api,
            "Пришли новый текст шапки (закреплённого сообщения) одним сообщением.\n"
            "Пустое сообщение или «-» — вернуть стандартный.\n\n" + hint,
            kb_back(),
        )
        return

    if payload.startswith("admin_ch_ren:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.set_state(user_id, S.ADMIN_CH_RENAME)
        fsm.update_data(user_id, channel_id=ch_id)
        await edit(msg_id, api,
                   "Введи название города в системе (например, «Москва»).\n"
                   "Именно его увидят продавцы и покупатели; название канала в MAX "
                   "останется как есть.", kb_back())
        return

    if payload.startswith("admin_ch_owner:"):
        channel_id = _int_tail(payload)
        if channel_id is None:
            return
        await _render_owner_picker(user_id, api, msg_id, channel_id)
        return

    if payload.startswith("admin_ch_owner_manual:"):
        ch_id = _int_tail(payload)
        if ch_id is None:
            return
        fsm.set_state(user_id, S.ADMIN_CH_OWNER)
        fsm.update_data(user_id, channel_id=ch_id)
        await edit(
            msg_id, api,
            "Пришли user_id или @username владельца канала — он получит все права "
            "модератора и сможет назначать своих модераторов.\n"
            "Чтобы снять владельца, пришли 0.",
            kb_back(),
        )
        return

    if payload.startswith("admin_owner_pick:"):
        parts = payload.split(":")
        if len(parts) != 3:
            return
        try:
            ch_id, owner_id = int(parts[1]), int(parts[2])
        except ValueError:
            return
        await _assign_owner(user_id, api, msg_id, ch_id, owner_id)
        return

    if payload.startswith("admin_owner_clear:"):
        ch_id = _int_tail(payload)
        if ch_id is None:
            return
        await _assign_owner(user_id, api, msg_id, ch_id, None)
        return

    if payload.startswith("admin_ch_del:"):
        try:
            ch_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        deactivate_channel(ch_id)
        log_action(user_id, audit.ACTION_CHANNEL_DEL, "channel", ch_id, ch_id)
        await _render_channels(user_id, api, msg_id)
        return

    # === КАТЕГОРИИ ===
    if payload == "admin_cats":
        await _render_categories(user_id, api, msg_id)
        return

    if payload == "admin_cat_add":
        fsm.set_state(user_id, S.ADMIN_CAT_ADD)
        fsm.update_data(user_id, parent_id=None)
        await edit(msg_id, api, "Введи название новой категории:", kb_back())
        return

    if payload.startswith("admin_cat_open:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        await _render_category_card(user_id, api, msg_id, cat_id)
        return

    if payload.startswith("admin_cat_sub:"):
        try:
            parent_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        # Проверяем предел вложенности: иначе дерево можно растить бесконечно
        path = get_category_path(parent_id)
        if len(path) >= MAX_CATEGORY_LEVELS:
            await edit(
                msg_id, api,
                f"⚠️  Достигнут предел вложенности — {MAX_CATEGORY_LEVELS} уровня.\n"
                "Подкатегорию можно добавить только к категориям более высокого уровня.",
                kb_category_card(parent_id, get_subcategories(parent_id), len(path),
                                 path[-2]["category_id"] if len(path) > 1 else None),
            )
            return
        fsm.set_state(user_id, S.ADMIN_CAT_ADD)
        fsm.update_data(user_id, parent_id=parent_id)
        await edit(msg_id, api, "Введи название новой подкатегории:", kb_back())
        return

    if payload.startswith("admin_cat_ren:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        fsm.set_state(user_id, S.ADMIN_CAT_RENAME)
        fsm.update_data(user_id, category_id=cat_id)
        await edit(msg_id, api, "Введи новое название категории:", kb_back())
        return

    if payload.startswith("admin_cat_del:"):
        try:
            cat_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        ok = delete_category(cat_id)
        if not ok:
            path = get_category_path(cat_id)
            from handlers import menu as menu_handler

            await menu_handler.notify_and_render(
                user_id, api, msg_id,
                "❌ Нельзя удалить категорию, в которой есть объявления.",
                f"{breadcrumb(ADMIN_CRUMB, '🗂 Категории')}\n"
                f"🗂  {' → '.join(n['name'] for n in path)}",
                kb_category_card(
                    cat_id,
                    get_subcategories(cat_id),
                    len(path) or 1,
                    path[-2]["category_id"] if len(path) > 1 else None,
                ),
            )
            return
        await _render_categories(user_id, api, msg_id)
        return

    # === МОДЕРАТОРЫ ===
    if payload == "admin_mods":
        await _render_moderators(user_id, api, msg_id)
        return

    if payload == "admin_mod_add":
        await _render_moderator_picker(user_id, api, msg_id)
        return

    if payload == "admin_mod_add_manual":
        fsm.set_state(user_id, S.ADMIN_MOD_ADD_ID)
        await edit(
            msg_id, api,
            "Пришли user_id или @username нового модератора:", kb_back(),
        )
        return

    if payload.startswith("admin_mod_pick:"):
        new_mod = _int_tail(payload)
        if new_mod is None:
            return
        await _render_moderator_channel_choice(user_id, api, msg_id, new_mod)
        return

    if payload.startswith("admin_mod_assign:"):
        parts = payload.split(":")
        try:
            uid = int(parts[1])
            ch = int(parts[2])
        except (IndexError, ValueError):
            return
        assign_moderator(uid, ch)
        log_action(user_id, audit.ACTION_MOD_ASSIGN, "user", uid, ch)
        fsm.set_state(user_id, S.IDLE)
        try:
            channels = get_all_channels_for_admin()
            chan_title = next((c["title"] for c in channels if c["channel_id"] == ch), str(ch))
            await notify.send_service(
                api, uid,
                (
                    f"🛡 Ты назначен модератором канала «{chan_title}».\n\n"
                    f"Открой панель модератора по кнопке ниже."
                ),
                keyboard=inline_kb([
                    [("🛡 Открыть панель", "mod_open"), ("✅  ОК", "dismiss")]
                ]),
            )
        except Exception:
            logger.exception("Не удалось уведомить модератора %s", uid)
        await _render_moderators(user_id, api, msg_id)
        return

    if payload.startswith("admin_mod_open:"):
        parts = payload.split(":")
        try:
            uid = int(parts[1])
            ch = int(parts[2])
        except (IndexError, ValueError):
            return
        await edit(msg_id, api, f"Модератор {uid} → канал {ch}", kb_moderator_card(uid, ch))
        return

    if payload.startswith("admin_mod_del:"):
        parts = payload.split(":")
        try:
            uid = int(parts[1])
            ch = int(parts[2])
        except (IndexError, ValueError):
            return
        if remove_moderator(uid, ch):
            log_action(user_id, audit.ACTION_MOD_REMOVE, "user", uid, ch)
            await _render_moderators(user_id, api, msg_id)
        else:
            await edit(
                msg_id, api,
                "Это владелец канала — снять его нельзя.\n"
                "Смените владельца на карточке канала.",
                kb_back(),
            )
        return

    # === ЖАЛОБЫ ===
    if payload == "admin_reports":
        await _render_reports(user_id, api, msg_id)
        return

    if payload.startswith("admin_rep:"):
        report_id = _int_tail(payload)
        if report_id is not None:
            await _render_report_card(user_id, api, msg_id, report_id)
        return

    if payload.startswith("admin_rep_restore:"):
        listing_id = _int_tail(payload)
        if listing_id is None:
            return
        restore_listing(listing_id)
        mark_listing_reports_reviewed(listing_id, user_id)
        log_action(user_id, audit.ACTION_LISTING_RESTORE, "listing", listing_id)
        await _notify_seller_about_listing(api, listing_id, "↩️ Объявление возвращено в каталог.")
        await _render_reports(user_id, api, msg_id)
        return

    if payload.startswith("admin_rep_delete:"):
        listing_id = _int_tail(payload)
        if listing_id is None:
            return
        delete_listing(listing_id)
        mark_listing_reports_reviewed(listing_id, user_id)
        log_action(user_id, audit.ACTION_LISTING_DELETE, "listing", listing_id)
        await _notify_seller_about_listing(
            api, listing_id, "🗑 Объявление удалено после жалоб."
        )
        await _render_reports(user_id, api, msg_id)
        return

    # === ПОЛЬЗОВАТЕЛИ И БЛОКИРОВКА ===
    if payload == "admin_users":
        await _render_users_picker(user_id, api, msg_id)
        return

    if payload.startswith("admin_user_open:"):
        target = _int_tail(payload)
        if target is not None:
            await _render_user_card(user_id, api, msg_id, target)
        return

    if payload.startswith("admin_user_reset_consent:"):
        target = _int_tail(payload)
        if target is not None:
            clear_user_consent(target, "pd")
            clear_user_consent(target, "offer")
            log_action(
                user_id, audit.ACTION_USER_FORGET, "user", target,
                details="согласие сброшено администратором",
            )
            await _render_user_card(user_id, api, msg_id, target)
        return

    if payload.startswith("admin_user_forget:"):
        target = _int_tail(payload)
        if target is not None:
            await _confirm_forget(user_id, api, msg_id, target)
        return

    if payload.startswith("admin_user_forget_ok:"):
        target = _int_tail(payload)
        if target is not None:
            await _forget_user(user_id, api, msg_id, target)
        return

    if payload.startswith("admin_user_forget_no:"):
        target = _int_tail(payload)
        if target is not None:
            await _render_user_card(user_id, api, msg_id, target)
        return

    if payload == "admin_user_search":
        fsm.set_state(user_id, S.ADMIN_USER_INPUT)
        await edit(
            msg_id, api,
            "Пришли user_id (число) или @username пользователя:",
            kb_back(),
        )
        return

    if payload.startswith("admin_user_block:"):
        target = _int_tail(payload)
        if target is None:
            return
        set_user_blocked(target, True)
        hidden = pause_seller_listings(target, reason="Продавец заблокирован")
        log_action(user_id, audit.ACTION_SELLER_BLOCK, "user", target,
                   details=f"скрыто объявлений: {hidden}")
        await _notify_user_blocked(api, target, True, hidden)
        await _render_user_card(user_id, api, msg_id, target)
        return

    if payload.startswith("admin_user_unblock:"):
        target = _int_tail(payload)
        if target is None:
            return
        set_user_blocked(target, False)
        log_action(user_id, audit.ACTION_SELLER_UNBLOCK, "user", target)
        await _notify_user_blocked(api, target, False)
        await _render_user_card(user_id, api, msg_id, target)
        return

    # === ПЛАТЕЖИ И ПРОДВИЖЕНИЕ ===
    if payload == "admin_payments":
        await _render_payments(user_id, api, msg_id)
        return

    if payload == "admin_paylog" or payload.startswith("admin_paylog:"):
        await _render_payments_log(user_id, api, msg_id, _int_tail(payload) or 0)
        return

    if payload.startswith("admin_pay:"):
        payment_id = _int_tail(payload)
        if payment_id is not None:
            await _render_payment_card(user_id, api, msg_id, payment_id)
        return

    if payload.startswith("admin_pay_ok:"):
        payment_id = _int_tail(payload)
        if payment_id is not None:
            await _confirm_payment(user_id, api, msg_id, payment_id)
        return

    if payload.startswith("admin_pay_no:"):
        payment_id = _int_tail(payload)
        if payment_id is not None:
            await _cancel_payment(user_id, api, msg_id, payment_id)
        return

    # === ВЫПЛАТЫ КАНАЛАМ ===
    if payload == "admin_payouts":
        await _render_payouts(user_id, api, msg_id)
        return

    if payload.startswith("admin_payout:"):
        channel_id = _int_tail(payload)
        if channel_id is not None:
            await _render_payout_card(user_id, api, msg_id, channel_id)
        return

    if payload.startswith("admin_payout_pay:"):
        channel_id = _int_tail(payload)
        if channel_id is not None:
            await _pay_out_channel(user_id, api, msg_id, channel_id)
        return

    if payload.startswith("admin_payout_hist:"):
        channel_id = _int_tail(payload)
        if channel_id is not None:
            await _render_payout_history(user_id, api, msg_id, channel_id)
        return

    if payload.startswith("admin_payout_tax:"):
        channel_id = _int_tail(payload)
        if channel_id is None:
            return
        info = get_channel_accrual(channel_id)
        current = int(info.get("owner_tax_percent") or 0)
        new_percent = 0 if current else 6
        set_channel_owner_tax(channel_id, new_percent)
        log_action(
            user_id, audit.ACTION_PAYOUT, "channel", channel_id, channel_id,
            details=(
                "налог из начислений: "
                + ("снят, владелец платит сам" if not new_percent else f"{new_percent}%")
            ),
        )
        await _render_payout_card(user_id, api, msg_id, channel_id)
        if info.get("owner_user_id"):
            try:
                await notify.send_warning(
                    api, info["owner_user_id"],
                    "🧾 Как считаются выплаты по каналу «"
                    f"{info.get('title')}»\n\n"
                    + _owner_formula_text(
                        int(info.get("owner_share_percent") or 100), new_percent
                    ),
                )
            except Exception:
                logger.exception("Не удалось объяснить владельцу формулу расчёта")
        return

    if payload.startswith("admin_payout_pct:"):
        channel_id = _int_tail(payload)
        if channel_id is None:
            return
        info = get_channel_accrual(channel_id)
        fsm.set_state(user_id, S.ADMIN_PAYOUT_PERCENT)
        fsm.update_data(user_id, payout_channel_id=channel_id)
        await edit(
            msg_id, api,
            f"{breadcrumb(ADMIN_CRUMB, '💸 Выплаты каналам')}\n\n"
            f"📢 {info['title']}\n"
            f"Текущая доля владельца: {int(info['owner_share_percent'])}%.\n\n"
            "Сколько процентов от начислений получает владелец канала?\n"
            "Напиши число от 0 до 100 (например 80 — остальное твоя комиссия).",
            kb_back(),
        )
        return

    # === ЖУРНАЛ ДЕЙСТВИЙ ===
    if payload == "admin_audit":
        rows = get_audit_log(limit=15)
        if not rows:
            # Не заставляем ходить в журнал, чтобы узнать, что он пуст
            await _warn_and_panel(user_id, api, msg_id, "📜 Журнал действий пока пуст.")
            return
        await edit(
            msg_id, api,
            f"{breadcrumb(ADMIN_CRUMB, '📜 Журнал действий')}\n\n" + audit.format_log(rows),
            kb_back(),
        )
        return

    # === НАСТРОЙКИ ===
    if payload == "admin_settings":
        await _render_settings(user_id, api, msg_id)
        return

    if payload == "admin_set_summary":
        from handlers import menu as menu_handler

        enabled = not get_hourly_summary(user_id)
        set_hourly_summary(user_id, enabled)
        await menu_handler.notify_and_render(
            user_id, api, msg_id,
            (
                "📊 Сводка раз в час включена: придёт, если в очереди есть объявления "
                "или новые жалобы (тихая сводка — раз в сутки)."
                if enabled
                else "📊 Сводка раз в час выключена: больше не приходит. "
                "Включить обратно — этой же кнопкой."
            ),
            breadcrumb(ADMIN_CRUMB, "⚙️ Настройки"),
            kb_settings(enabled),
        )
        return

    if payload == "admin_summary_now":
        await _send_summary_now(user_id, api, msg_id)
        return

    if payload == "admin_backup":
        from handlers import menu as menu_handler

        await menu_handler.notify_and_render(
            user_id, api, msg_id,
            "💾 Собираю резервную копию — пришлю файлом через несколько секунд.",
            breadcrumb(ADMIN_CRUMB, "⚙️ Настройки"),
            kb_settings(get_hourly_summary(user_id)),
        )
        await _send_backup_now(api, user_id)
        return

    # === ТИХИЙ РЕЖИМ АДМИНА ===
    if payload == "admin_notify":
        await _render_admin_mute(user_id, api, msg_id)
        return

    if payload.startswith("admin_mute:"):
        try:
            hours = int(payload.split(":", 1)[1])
        except ValueError:
            return
        if hours > 0:
            set_mute(user_id, None, hours)
            log_action(user_id, audit.ACTION_QUIET_ON, "admin", None, None,
                       details=f"тихий режим {hours} ч")
        else:
            clear_mute(user_id, None)
            log_action(user_id, audit.ACTION_QUIET_OFF, "admin", None, None)
        await _render_admin_mute(user_id, api, msg_id)
        return


async def _render_admin_mute(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Тихий режим админа: выключает уведомления только ему и никого не уведомляет."""
    text = (
        "🔔 Уведомления администратора\n\n"
        f"{notify.mute_status_text(user_id, None)}\n\n"
        "Тихий режим админа действует только для него — по договорённости "
        "никому об этом не сообщается."
    )
    await edit(
        msg_id, api, text,
        kb_mute_settings("admin_mute", "admin_settings", is_muted(user_id, None)),
    )


def _valid_name(raw: str, what: str) -> tuple[Optional[str], Optional[str]]:
    """Название категории/канала/города: 2–64 символа без управляющих символов."""
    text = clean_text(raw, 200).strip()
    if len(text) < 2:
        return None, f"Слишком короткое {what}: минимум 2 символа."
    if len(text) > 64:
        return None, f"Слишком длинное {what}: максимум 64 символа."
    return text, None


def _int_tail(payload: str) -> Optional[int]:
    """Достаёт число из payload вида 'prefix:123'."""
    try:
        return int(payload.split(":", 1)[1])
    except (IndexError, ValueError):
        return None


async def _render_reports(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    rows = get_new_reports(limit=10)
    if not rows:
        await _warn_and_panel(user_id, api, msg_id, "🚩 Жалобы\n\nНовых жалоб нет.")
        return
    await edit(
        msg_id, api,
        f"{breadcrumb(ADMIN_CRUMB, '🚩 Жалобы')} ({len(rows)}):",
        kb_reports(rows),
    )


async def _render_report_card(
    user_id: int, api: MaxAPI, msg_id: Optional[str], report_id: int
) -> None:
    report = get_report(report_id)
    if not report:
        await _render_reports(user_id, api, msg_id)
        return
    listing_id = report.get("listing_id") or 0
    seller_id = report.get("seller_id") or 0
    text = (
        f"{breadcrumb(ADMIN_CRUMB, '🚩 Жалобы')}\n\n"
        f"🚩 Жалоба #{report_id}\n\n"
        f"📦 {report.get('listing_title') or 'объявление удалено'}\n"
        f"📊  Статус объявления: {report.get('listing_status') or '—'}\n"
        f"👤  Продавец: {seller_id or '—'}\n"
        f"🙋  Заявитель: {report.get('reporter_username') or report.get('reporter_id')}\n"
        f"📝  Причина: {report.get('comment') or report.get('reason') or '—'}"
    )
    await edit(msg_id, api, text, kb_report_card(listing_id, seller_id))


async def _render_users_picker(
    user_id: int, api: MaxAPI, msg_id: Optional[str]
) -> None:
    """«👥 Пользователи»: список последних подключившихся вместо ввода id.

    Тот же экран решает задачу удаления персональных данных по нику: найти человека
    можно кнопкой, а не вспоминать числовой id.
    """
    limit = 10
    users = list_recent_users(limit)
    total = count_users()
    text = f"{breadcrumb(ADMIN_CRUMB, '👥 Пользователи')}\n\nКого открыть?\n"
    if users:
        text += f"Показаны {len(users)} из {total}.\n"
    else:
        text += "Пока никто не писал боту.\n"
    text += (
        "\nВ карточке можно заблокировать человека или удалить его персональные "
        "данные по требованию (152-ФЗ). Ручной поиск по id или @username — кнопкой."
    )
    await edit(
        msg_id, api, text,
        kb_user_picker(users, "admin_user_open", "admin_user_search", "admin_menu"),
    )


async def _confirm_forget(
    user_id: int, api: MaxAPI, msg_id: Optional[str], target_id: int
) -> None:
    """Подтверждение необратимого удаления персональных данных."""
    person = get_user(target_id) or {}
    who = person.get("username") or target_id
    await edit(
        msg_id, api,
        f"{breadcrumb(ADMIN_CRUMB, '👥 Пользователи')}\n\n"
        f"🗑 Удалить персональные данные «{who}»?\n\n"
        "Будут удалены: имя и ник в боте, ссылка на профиль, содержание объявлений "
        "и фотографии, тексты служебных запросов боту. Объявления снимаются "
        "с публикации.\n"
        "Останутся технический идентификатор, отметка об удалении и блокировка — "
        "это описано в Политике (п. 9.3).\n\n"
        "Действие необратимо.",
        inline_kb([
            [("🗑 Удалить безвозвратно", f"admin_user_forget_ok:{target_id}")],
            [("⬅️  Отмена", f"admin_user_forget_no:{target_id}")],
        ]),
    )


async def _forget_user(
    user_id: int, api: MaxAPI, msg_id: Optional[str], target_id: int
) -> None:
    """Удаляет персональные данные и уведомляет человека об этом."""
    try:
        removed = delete_user_data(target_id)
    except Exception:
        logger.exception("Не удалось удалить данные пользователя %s", target_id)
        await _warn_and_panel(
            user_id, api, msg_id,
            "⚠️ Не удалось удалить данные — смотрите лог бота.",
        )
        return
    log_action(
        user_id, audit.ACTION_USER_FORGET, "user", target_id,
        details=(
            f"объявлений {removed['listings']}, фото {removed['photos']}, "
            f"диалогов {removed['dialogs']}, сообщений {removed['messages']}"
        ),
    )
    try:
        await api.send_message(
            user_id=target_id,
            text=(
                "🗑 Персональные данные, связанные с этим аккаунтом, удалены по "
                "требованию администратора: имя, ник, объявления, фотографии "
                "и служебные запросы боту. Технический идентификатор сохранён, "
                "чтобы нельзя было обойти блокировку."
            ),
        )
    except Exception:
        logger.info("Не удалось уведомить %s об удалении данных", target_id)
    await _warn_and_panel(
        user_id, api, msg_id,
        "✅ Персональные данные удалены. Объявления сняты с публикации.",
    )


async def _render_user_card(
    user_id: int, api: MaxAPI, msg_id: Optional[str], target_id: int
) -> None:
    target = get_user(target_id)
    if not target:
        await _warn_and_panel(
            user_id, api, msg_id,
            "❌ Пользователь не найден — он ни разу не открывал бота.",
        )
        return
    blocked = bool(target.get("is_blocked"))
    deleted = bool(target.get("deleted_at"))
    text = (
        f"{breadcrumb(ADMIN_CRUMB, '👥 Пользователи')}\n\n"
        f"👤 Пользователь {target_id}\n"
        f"Имя: {target.get('username') or '—'}\n"
        f"Роль: {target.get('role') or 'user'}\n"
        f"Статус: {'🚫 заблокирован' if blocked else '✅ активен'}"
    )
    if deleted:
        text += (
            f"\nДанные: 🗑 удалены {timefmt.fmt(target.get('deleted_at'))}\n"
            "Персональные данные этого человека уничтожены, повторное удаление не "
            "требуется."
        )
    consents = (
        f"\nСогласие на ПДн: {'✅' if target.get('consent_pd_at') else '—'}"
        f"\nОферта: {'✅' if target.get('consent_offer_at') else '—'}"
    )
    text += consents
    await edit(
        msg_id, api, text,
        kb_user_card(
            target_id, blocked, deleted,
            has_consent=bool(target.get("consent_pd_at") or target.get("consent_offer_at")),
        ),
    )


async def _notify_user_blocked(api: MaxAPI, target_id: int, blocked: bool, hidden: int = 0) -> None:
    try:
        if blocked:
            text = "🚫 Администратор заблокировал подачу объявлений."
            if hidden:
                text += f"\nСкрыто твоих объявлений: {hidden}."
        else:
            text = "✅ Блокировка снята. Можно снова подавать объявления."
        # Эфемерная плашка: это уведомление, а не экран с действиями
        await notify.send_warning(api, target_id, text)
    except Exception:
        logger.exception("Не удалось уведомить пользователя %s о блокировке", target_id)


async def _notify_seller_about_listing(api: MaxAPI, listing_id: int, text: str) -> None:
    listing = get_listing(listing_id)
    if not listing:
        return
    try:
        await notify.send_warning(
            api, listing["seller_id"], f"{text}\n\n📦 {listing['title']}"
        )
    except Exception:
        logger.exception("Не удалось уведомить продавца %s", listing.get("seller_id"))


async def _render_payments(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Экран «Платежи»: заявки на подтверждение и вход в таблицу всех оплат.

    Пустой список — **не** повод уводить человека в админ-панель: кнопка «🧾 Все
    оплаты» живёт на этом экране, и без неё в таблицу было не попасть (так и вышло
    на первой версии).
    """
    rows = list_pending_payments(limit=10)
    if rows:
        text = f"{breadcrumb(ADMIN_CRUMB, '💰 Платежи')} ({len(rows)}):"
    else:
        text = (
            f"{breadcrumb(ADMIN_CRUMB, '💰 Платежи')}\n\n"
            "Заявок на оплату нет.\n"
            "Проведённые оплаты и почта для чеков — в «🧾 Все оплаты»."
        )
    await edit(msg_id, api, text, kb_payments(rows))


async def _render_payments_log(
    user_id: int, api: MaxAPI, msg_id: Optional[str], offset: int = 0
) -> None:
    """Таблица оплат для админа: суммы, статусы и почта для чека.

    Нужна, чтобы раз в месяц формировать чеки в «Мой налог» по списку и не
    выискивать адреса в переписке.
    """
    from keyboards import kb_payments_log

    page_size = 8
    offset = max(0, int(offset or 0))
    rows = get_payments_log(limit=page_size, offset=offset)
    total = count_payments()
    if not rows:
        # Не уводим в админ-панель: экран остаётся, чтобы можно было вернуться к заявкам
        await edit(
            msg_id, api,
            (
                f"{breadcrumb(ADMIN_CRUMB, '💰 Платежи')} → 🧾 Все оплаты\n\n"
                "Записей нет — оплат пока не было."
            ),
            kb_payments_log([], offset, page_size),
        )
        return
    shown = f"{offset + 1}–{offset + len(rows)} из {total}"
    emails = sum(1 for row in rows if row.get("email"))
    await edit(
        msg_id, api,
        (
            f"{breadcrumb(ADMIN_CRUMB, '💰 Платежи')} → 🧾 Все оплаты ({shown})\n\n"
            f"📧 С почтой для чека на этой странице: {emails} из {len(rows)}\n"
            "Нажми на строку — откроется заявка."
        ),
        kb_payments_log(rows, offset, page_size),
    )


async def _render_payment_card(
    user_id: int, api: MaxAPI, msg_id: Optional[str], payment_id: int
) -> None:
    payment = get_payment(payment_id)
    if not payment:
        await _render_payments(user_id, api, msg_id)
        return
    listing = get_listing(payment["listing_id"]) if payment.get("listing_id") else None
    is_placement = (payment.get("kind") or "promotion") == "placement"
    if is_placement:
        ch = get_channel(payment.get("channel_id")) if payment.get("channel_id") else None
        kind_line = (
            "📢 Размещение в канале: "
            f"«{ch['title'] if ch else payment.get('channel_id')}»"
            + (f" ({ch['city']})" if ch and ch.get("city") else "")
        )
        term_line = "🔁 Разово, за размещение"
    else:
        kind_line = "⬆️ Продвижение объявления"
        term_line = f"⬆️ Срок: {payment.get('days')} дн."
    text = (
        f"{breadcrumb(ADMIN_CRUMB, '💰 Платежи')}\n\n"
        f"💰 Заявка #{payment_id}\n"
        f"{kind_line}\n\n"
        f"📦 {listing['title'] if listing else 'объявление удалено'}\n"
        f"{term_line}\n"
        f"💵 Сумма: {payment.get('amount')} ₽\n"
        f"👤 Продавец: {payment.get('user_id')}\n"
        f"📊  Статус: {payment.get('status')}\n"
        f"📧 Почта для чека: {payment.get('email') or 'не указана'}\n"
        f"🆔 Идентификатор: {payment.get('external_id')}"
    )
    await edit(msg_id, api, text, kb_payment_card(payment_id))


async def _notify_seller_promotion(api: MaxAPI, payment: dict, activated: bool) -> None:
    """Информационная плашка продавцу по заявке — эфемерная, как и все остальные.

    Раньше это было обычное сообщение: оно не удалялось никогда и висело в чате
    рядом с меню. Теперь живёт по общему правилу — до следующего действия продавца.
    """
    seller_id = payment.get("user_id")
    if not seller_id:
        return
    listing = get_listing(payment["listing_id"]) if payment.get("listing_id") else None
    title = listing["title"] if listing else "объявление"
    is_placement = (payment.get("kind") or "promotion") == "placement"
    if activated:
        text = (
            f"⭐ Оплата подтверждена: объявление «{title}» поднято в каталоге "
            f"на {payment.get('days')} дн."
        )
    elif is_placement:
        text = (
            f"❌ Оплата размещения не подтверждена: объявление «{title}» не "
            "опубликовано.\nЕсли это ошибка — напиши администратору."
        )
    else:
        text = (
            f"❌ Заявка на продвижение объявления «{title}» отклонена.\n"
            "Если это ошибка — напиши администратору."
        )
    try:
        await notify.send_warning(api, seller_id, text)
    except Exception:
        logger.exception("Не удалось уведомить продавца %s о продвижении", seller_id)


async def _confirm_payment(
    user_id: int, api: MaxAPI, msg_id: Optional[str], payment_id: int
) -> None:
    """Подтверждает оплату: включает продвижение или публикует размещение."""
    from utils.billing import apply_successful_payment

    payment = get_payment(payment_id)
    if not payment:
        await _render_payments(user_id, api, msg_id)
        return
    if not mark_payment_succeeded(payment_id):
        from handlers import menu as menu_handler

        await menu_handler.notify_and_render(
            user_id, api, msg_id,
            "Эта заявка уже обработана.",
            f"{breadcrumb(ADMIN_CRUMB, '💰 Платежи')}",
            kb_payments(list_pending_payments(limit=10)),
        )
        return

    # Одна точка для обоих видов оплаты: продвижение и размещение в канале
    seller_text = await apply_successful_payment(api, payment)
    if (payment.get("kind") or "promotion") == "placement":
        log_action(
            user_id, audit.ACTION_PLACEMENT_PAID, "listing", payment["listing_id"],
            payment.get("channel_id"),
            details=f"заявка #{payment_id}, {payment.get('amount')} ₽",
        )
        try:
            await notify.send_warning(api, payment["user_id"], seller_text)
        except Exception:
            logger.exception("Не удалось уведомить продавца об оплате размещения")
    else:
        log_action(
            user_id, audit.ACTION_PROMO_ACTIVATED, "listing", payment["listing_id"],
            details=f"заявка #{payment_id}, {payment.get('days')} дн.",
        )
        await _notify_seller_promotion(api, payment, activated=True)
    await _render_payments(user_id, api, msg_id)


async def _cancel_payment(
    user_id: int, api: MaxAPI, msg_id: Optional[str], payment_id: int
) -> None:
    if not mark_payment_cancelled(payment_id):
        from handlers import menu as menu_handler

        await menu_handler.notify_and_render(
            user_id, api, msg_id,
            "Эта заявка уже обработана.",
            f"{breadcrumb(ADMIN_CRUMB, '💰 Платежи')}",
            kb_payments(list_pending_payments(limit=10)),
        )
        return
    payment = get_payment(payment_id) or {}
    log_action(
        user_id, audit.ACTION_PAYMENT_CANCELLED, "listing", payment.get("listing_id"),
        details=f"заявка #{payment_id}",
    )
    if (payment.get("kind") or "promotion") == "placement" and payment.get("channel_id"):
        # Иначе объявление навсегда осталось бы «ждущим оплаты» и выпало из очереди
        try:
            set_listing_channel_status(
                payment["listing_id"], payment["channel_id"], "pending",
            )
        except Exception:
            logger.exception("Не удалось вернуть объявление в очередь модерации")
    await _notify_seller_promotion(api, payment, activated=False)
    await _render_payments(user_id, api, msg_id)


async def _render_payouts(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Каналы с невыплаченными начислениями за платное размещение."""
    rows = list_channel_accruals()
    if not rows:
        await _warn_and_panel(
            user_id, api, msg_id,
            "💸 Выплаты каналам\n\nНачислений за платное размещение пока нет.",
        )
        return
    total = sum((row["accrued"] for row in rows), Decimal("0"))
    await edit(
        msg_id, api,
        f"{breadcrumb(ADMIN_CRUMB, '💸 Выплаты каналам')} ({len(rows)}):\n\n"
        f"Начислено всего: {_money(total)} ₽\n"
        "Выбери канал: там доля владельца, сумма к выплате и отметка «выплачено».",
        kb_payout_channels(rows),
    )


def _money(value) -> str:
    """Деньги без лишних нулей (реализация — в `utils.common.fmt_money`)."""
    return fmt_money(value, currency=False)


def _payout_split(accrued, percent: int, tax_percent: int = 0) -> tuple[Decimal, Decimal]:
    """(вся сумма, к выплате владельцу) с округлением до копеек.

    Считает та же функция, что и выплату в БД, — чтобы карточка и запись не расходились.
    """
    breakdown = payout_breakdown(accrued, percent, tax_percent)
    return breakdown["accrued"], breakdown["payout"]


async def _render_payout_card(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """Карточка расчётов по каналу: начислено, налог, доля владельца, к выплате."""
    info = get_channel_accrual(channel_id)
    percent = int(info.get("owner_share_percent") or 100)
    tax = int(info.get("owner_tax_percent") or 0)
    breakdown = info.get("breakdown") or payout_breakdown(
        info.get("accrued"), percent, tax
    )
    text = (
        f"{breadcrumb(ADMIN_CRUMB, '💸 Выплаты каналам')}\n\n"
        f"📢 {info.get('title')}"
        + (f" ({info['city']})" if info.get("city") else "")
        + "\n"
        f"💰 Начислено: {_money(breakdown['accrued'])} ₽ · "
        f"платежей: {info.get('payments_count') or 0}\n"
    )
    if tax:
        text += (
            f"🧾 Налог {tax}%: −{_money(breakdown['tax'])} ₽ "
            f"→ база {_money(breakdown['base'])} ₽\n"
        )
    text += (
        f"👤 Доля владельца: {percent}% · комиссия сервиса: {100 - percent}%\n"
        f"➡️ К выплате: {_money(breakdown['payout'])} ₽"
    )
    if not info.get("payments_count"):
        text += "\n\nНевыплаченных начислений нет."
    await edit(
        msg_id, api, text, kb_payout_card(channel_id, bool(info.get("payments_count")), tax)
    )


async def _pay_out_channel(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """Фиксирует выплату владельцу: помечает начисления выплаченными."""
    info = get_channel_accrual(channel_id)
    percent = int(info.get("owner_share_percent") or 100)
    tax_percent = int(info.get("owner_tax_percent") or 0)
    payout = create_channel_payout(channel_id, percent, user_id, tax_percent)
    if not payout:
        await _render_payout_card(user_id, api, msg_id, channel_id)
        return
    log_action(
        user_id, audit.ACTION_PAYOUT, "channel", channel_id, channel_id,
        details=(
            f"выплата #{payout['payout_id']}: {_money(payout['amount'])} ₽ "
            f"({percent}% от базы {_money(payout['breakdown']['base'])} ₽"
            + (f", налог {tax_percent}%" if tax_percent else "")
            + f", платежей {payout['payments_count']})"
        ),
    )
    owner_id = info.get("owner_user_id")
    if owner_id:
        try:
            await notify.send_warning(
                api, owner_id,
                f"💸 Выплата за платное размещение: {_money(payout['amount'])} ₽ "
                f"по каналу «{info.get('title')}». Спасибо за работу!",
            )
        except Exception:
            logger.exception("Не удалось уведомить владельца канала о выплате")
    await _render_payouts(user_id, api, msg_id)


async def _render_payout_history(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """История выплат по каналу — чтобы не спорить «сколько уже перевели»."""
    info = get_channel_accrual(channel_id)
    rows = list_channel_payouts(channel_id)
    text = f"{breadcrumb(ADMIN_CRUMB, '💸 Выплаты каналам')}\n\n📢 {info.get('title')}\n"
    if not rows:
        text += "\nВыплат ещё не было."
    else:
        text += f"\nВыплат: {len(rows)}\n"
        for row in rows:
            stamp = timefmt.fmt(row.get("created_at"))
            text += (
                f"• {stamp} — {_money(row.get('amount'))} ₽ "
                f"({int(row.get('owner_share_percent') or 0)}% от начислений, "
                f"платежей {row.get('payments_count')})\n"
            )
    await edit(msg_id, api, text, kb_payout_history(channel_id))


async def _set_payout_percent(
    user_id: int, api: MaxAPI, msg_id: Optional[str], text: str, data: dict
) -> None:
    """Сохраняет долю владельца канала: процент вводится один раз и живёт в БД."""
    channel_id = data.get("payout_channel_id")
    if not channel_id:
        fsm.set_state(user_id, S.IDLE)
        await _render_payouts(user_id, api, msg_id)
        return
    try:
        percent = int(str(text).strip().replace("%", ""))
    except ValueError:
        await edit(msg_id, api, "❌ Нужно число от 0 до 100, например 80.", kb_back())
        return
    if percent < 0 or percent > 100:
        await edit(msg_id, api, "❌ Процент должен быть от 0 до 100.", kb_back())
        return
    set_channel_owner_share(channel_id, percent)
    log_action(
        user_id, audit.ACTION_PAYOUT_PERCENT, "channel", channel_id, channel_id,
        details=f"доля владельца {percent}%",
    )
    fsm.set_state(user_id, S.IDLE)
    fsm.update_data(user_id, payout_channel_id=None)
    await _render_payout_card(user_id, api, msg_id, channel_id)


async def _render_settings(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Экран настроек: состояние сводки видно по подписи кнопки."""
    await edit(
        msg_id, api,
        breadcrumb(ADMIN_CRUMB, "⚙️ Настройки"),
        kb_settings(get_hourly_summary(user_id)),
    )


async def _send_summary_now(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Показывает сводку сразу — не дожидаясь часа и не завися от расписания."""
    import asyncio

    from handlers import menu as menu_handler
    from utils import notify
    from utils.summary import build_summary

    try:
        text, _has_news = await asyncio.to_thread(build_summary)
    except Exception:
        logger.exception("Не удалось собрать сводку по кнопке")
        await notify.send_warning(api, user_id, "⚠️ Не удалось собрать сводку — смотри лог.")
        return
    await menu_handler.notify_and_render(
        user_id, api, msg_id, text,
        breadcrumb(ADMIN_CRUMB, "⚙️ Настройки"),
        kb_settings(get_hourly_summary(user_id)),
    )


async def _send_backup_now(api: MaxAPI, user_id: int) -> None:
    """Бэкап по кнопке: тот же снимок, что уходит ночью, но сразу и с ответом."""
    import asyncio

    from utils import db_backup, notify

    try:
        filename, payload, counts = await asyncio.to_thread(db_backup.build_backup)
    except Exception:
        logger.exception("Не удалось собрать резервную копию по кнопке")
        await notify.send_warning(api, user_id, "⚠️ Не удалось собрать бэкап — смотри лог.")
        return
    sent = await api.send_file(
        user_id, filename, payload, db_backup.backup_caption(filename, payload, counts)
    )
    if not sent:
        await notify.send_warning(
            api, user_id,
            "⚠️ Файл собрался, но MAX не принял отправку. Смотри лог бота.",
        )


async def _notify_new_owner(api: MaxAPI, owner_id: int, channel_id: int) -> bool:
    """Сообщает владельцу канала, что ему открыт доступ, и даёт кнопку панели.

    Возвращает True, если сообщение ушло. Самая частая причина неудачи — человек
    ещё ни разу не открывал бота: MAX не даёт писать тому, кто не нажимал «Начать».
    """
    try:
        ch = get_channel(channel_id)
        title = ch["title"] if ch else str(channel_id)
        guide_url = f"{(WEBHOOK_URL or '').rstrip('/')}/guide"
        rows: list = [[("👑 Открыть панель владельца", "mod_open"), ("✅  ОК", "dismiss")]]
        if WEBHOOK_URL:
            # Гайд на пять минут: владельцу проще начать с инструкции, чем с панели
            rows.insert(0, [{"type": "link", "text": "📘 Гайд для владельца",
                             "url": guide_url}])
        sent = await notify.send_service(
            api, owner_id,
            (
                f"👑 Ты назначен владельцем канала «{title}».\n\n"
                "Тебе доступны все функции модератора: проверка объявлений, настройки "
                "канала и назначение своих модераторов.\n\n"
                "Если это впервые — открой гайд: там по шагам, что делать."
            ),
            keyboard=inline_kb(rows),
        )
        if not sent:
            logger.warning("Уведомление владельцу %s не ушло", owner_id)
        return bool(sent)
    except Exception:
        logger.exception("Не удалось уведомить владельца канала %s", owner_id)
        return False


async def _approve_current(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Одобрение из админской очереди: публикация или заявка на оплату размещения."""
    from handlers.publishing import publish_listing_to_channel, requires_payment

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

    # Идемпотентность: повторное нажатие «Одобрить» не публикует второй пост.
    if not claim_listing_for_channel(listing_id, channel_id):
        logger.info("Объявление %s в канале %s уже обработано", listing_id, channel_id)
        await _show_next_for_moderation(user_id, api, msg_id)
        return

    # Платный раздел: публикуем не сейчас, а после оплаты продавцом
    gate = await requires_payment(api, listing, channel_id, user_id)
    if gate["needed"]:
        await edit(
            msg_id, api,
            f"✅ Объявление «{listing['title']}» одобрено.\n\n"
            f"💳 Размещение в этом разделе платное: {gate['price']} ₽.\n"
            "Продавец получил заявку на оплату — объявление выйдет в канал "
            "сразу после подтверждения оплаты.",
            kb_back(),
        )
        return

    result = await publish_listing_to_channel(api, listing_id, channel_id, user_id)
    if not result["ok"]:
        await edit(
            msg_id, api,
            "⚠️  Не удалось опубликовать объявление в канал. Попробуй ещё раз.",
            kb_back(),
        )
        return

    await _notify_seller_approved(api, listing)
    await _show_next_for_moderation(user_id, api, msg_id)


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
    text = clean_text((body.get("text") or "")).strip()

    if state == S.ADMIN_CAT_ADD:
        name, error = _valid_name(text, "название категории")
        if error:
            await edit(msg_id, api, f"❌ {error}\nЕщё раз:", kb_back())
            return
        parent_id = data.get("parent_id")
        add_category(name, parent_id=parent_id)
        fsm.set_state(user_id, S.IDLE)
        if parent_id:
            await _render_category_card(user_id, api, msg_id, parent_id)
        else:
            await _render_categories(user_id, api, msg_id)
        return

    if state == S.ADMIN_CAT_RENAME:
        name, error = _valid_name(text, "название категории")
        if error:
            await edit(msg_id, api, f"❌ {error}\nЕщё раз:", kb_back())
            return
        cat_id = data.get("category_id")
        if cat_id:
            rename_category(cat_id, name)
        fsm.set_state(user_id, S.IDLE)
        await _render_categories(user_id, api, msg_id)
        return

    if state == S.ADMIN_CH_ADD_ID:
        try:
            ch_id = int(text.strip())
        except ValueError:
            await edit(msg_id, api, "❌ chat_id должен быть числом. Ещё раз:", kb_back())
            return
        fsm.update_data(user_id, new_channel_id=ch_id)
        fsm.set_state(user_id, S.ADMIN_CH_ADD_CITY)
        await edit(msg_id, api, "Теперь введи название города для этого канала:", kb_back())
        return
    if state == S.ADMIN_CH_ADD_CITY:
        ch_id = data.get("new_channel_id")
        if not ch_id:
            fsm.set_state(user_id, S.IDLE)
            await _render_channels(user_id, api, msg_id)
            return
        city, error = _valid_name(text, "название города")
        if error:
            await edit(msg_id, api, f"❌ {error}\nЕщё раз:", kb_back())
            return
        # Настоящее имя канала в MAX узнаём у API, чтобы «Объявления Москвы» не
        # стало названием города: в системе у канала будет введённое «Москва».
        try:
            info = await api.get_chat(ch_id) or {}
        except Exception:
            info = {}
            logger.exception("Не удалось получить данные канала %s", ch_id)
        max_title = str(info.get("title") or "").strip() or city
        add_channel(ch_id, max_title, city)
        log_action(user_id, audit.ACTION_CHANNEL_ADD, "channel", ch_id, ch_id, details=city)
        # Запоминаем ссылку канала: по ней кнопка «Вернуться в канал» вернёт человека.
        # is_public нужен карточке: у приватного канала ссылка — приглашение.
        if info:
            try:
                set_channel_link(
                    ch_id,
                    str(info.get("link") or ""),
                    bool(info["is_public"]) if "is_public" in info else None,
                )
            except Exception:
                logger.exception("Не удалось сохранить ссылку канала %s", ch_id)
        # Публикуем шапку в канал и пытаемся закрепить.
        # Кнопки ведут в бота со ссылкой на этот канал (start=ch_<id>): тогда в меню
        # появляется кнопка «Вернуться в канал».
        try:
            bot_url = ""
            try:
                bot_url = bot_deep_link(await api.get_username(), f"ch_{ch_id}")
            except Exception:
                logger.exception("Не удалось получить ссылку на бота")
            resp = await api.publish_channel_header(
                ch_id, kb_channel_header(bot_url), text=channel_header_text(get_channel(ch_id))
            )
            if isinstance(resp, dict) and "error" in resp:
                await notify.send_warning(
                    api, user_id,
                    f"⚠️  Канал добавлен, но опубликовать шапку не удалось.\n"
                    f"Проверь, что бот — админ канала {ch_id}.\n"
                    f"Ошибка: {resp.get('error')}",
                )
            else:
                header_msg_id = extract_message_id(resp)
                if header_msg_id:
                    set_channel_header_mid(ch_id, header_msg_id)
                    pin_resp = await api.pin_message(ch_id, header_msg_id, notify=False)
                    pinned = isinstance(pin_resp, dict) and "error" not in pin_resp \
                        and pin_resp.get("success") is not False
                    if pinned:
                        await notify.send_warning(
                            api, user_id,
                            f"✅ Канал «{text}» добавлен. Шапка опубликована и закреплена.",
                        )
                    else:
                        await notify.send_warning(
                            api, user_id,
                            f"✅ Канал «{text}» добавлен. Шапка опубликована, но закрепить не удалось.\n"
                            f"Проверь права бота в канале.",
                        )
                else:
                    await notify.send_warning(
                        api, user_id,
                        f"✅ Канал «{text}» добавлен. Шапку нужно закрепить вручную.",
                    )
        except Exception:
            logger.exception("Ошибка публикации/закрепа шапки в канал %s", ch_id)
        fsm.set_state(user_id, S.IDLE)
        await _render_channels(user_id, api, msg_id)
        return
    if state == S.ADMIN_CH_RENAME:
        name, error = _valid_name(text, "название города")
        if error:
            await edit(msg_id, api, f"❌ {error}\nЕщё раз:", kb_back())
            return
        ch_id = data.get("channel_id")
        if ch_id:
            rename_channel_city(ch_id, name)
        fsm.set_state(user_id, S.IDLE)
        if ch_id:
            await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if state == S.ADMIN_CH_HEADER:
        ch_id = data.get("channel_id")
        if not ch_id:
            fsm.set_state(user_id, S.IDLE)
            await _render_channels(user_id, api, msg_id)
            return
        raw = (text or "").strip()
        if raw in ("-", "сброс", "стандартный"):
            raw = ""
        header_text = clean_text(raw, 1000)
        if raw and len(header_text) < 5:
            await edit(msg_id, api, "❌ Слишком короткий текст. Ещё раз (или «-»):",
                       kb_back())
            return
        set_channel_header_text(ch_id, header_text)
        # Применяем сразу: правим закреплённое сообщение, а не ждём перезапуска
        applied = await _apply_channel_header(api, ch_id)
        fsm.set_state(user_id, S.IDLE)
        note = "" if applied else (
            "\n\n⚠️ В канал записать не удалось — проверь, что бот админ канала."
        )
        await _render_channel_card(user_id, api, msg_id, ch_id, note=note)
        return

    if state == S.ADMIN_CH_OWNER:
        raw = text.strip()
        if raw in ("0", "-", "снять"):
            owner_id = 0
        else:
            found = _resolve_user(raw)
            if not found:
                await edit(msg_id, api, USER_NOT_FOUND + "\n\n0 — снять владельца.", kb_back())
                return
            owner_id = found
        ch_id = data.get("channel_id")
        if ch_id:
            set_channel_owner(ch_id, owner_id or None)
            log_action(
                user_id, audit.ACTION_OWNER_SET, "channel", ch_id, ch_id,
                details=f"владелец: {owner_id}" if owner_id else "владелец снят",
            )
            if owner_id:
                await _notify_new_owner(api, owner_id, ch_id)
        fsm.set_state(user_id, S.IDLE)
        if ch_id:
            await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if state == S.ADMIN_USER_INPUT:
        target = _resolve_user(text)
        if not target:
            await edit(msg_id, api, USER_NOT_FOUND, kb_back())
            return
        fsm.set_state(user_id, S.IDLE)
        await _render_user_card(user_id, api, msg_id, target)
        return

    if state == S.ADMIN_MOD_ADD_ID:
        new_mod = _resolve_user(text)
        if not new_mod:
            await edit(msg_id, api, USER_NOT_FOUND, kb_back())
            return
        await _render_moderator_channel_choice(user_id, api, msg_id, new_mod)
        return

    if state == S.ADMIN_PAYOUT_PERCENT:
        await _set_payout_percent(user_id, api, msg_id, text, data)
        return

    if state == S.ADMIN_REJECT_REASON:
        if len(text) < 3:
            await edit(msg_id, api, "❌ Слишком короткая причина. Ещё раз:", kb_back())
            return
        listing_id = data.get("current_listing_id")
        channel_id = data.get("current_channel_id")
        if listing_id and channel_id:
            listing = get_listing(listing_id)
            reject_listing_in_channel(listing_id, channel_id, text, user_id)
            log_action(user_id, audit.ACTION_REJECT, "listing", listing_id, channel_id, details=text)
            if listing:
                await _notify_seller_rejected(api, listing, text)
        await _show_next_for_moderation(user_id, api, msg_id)
        return