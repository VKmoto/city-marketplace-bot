"""
Роль «Модератор канала». Доступ ограничен каналами, которые выданы пользователю:
их может быть несколько, права проверяются точечно по каждому каналу.
"""
import logging
from typing import Optional

from config import ADMIN_USER_ID
from max_api import MaxAPI
from models import (
    is_moderator_of,
    is_channel_owner,
    user_is_channel_owner as is_channel_owner_anywhere,
    get_moderator_channels,
    get_channel,
    get_channel_moderators,
    assign_moderator,
    remove_moderator,
    get_user,
    get_listings_for_moderation,
    get_pending_listings_count,
    get_listing,
    get_listing_photos,
    approve_listing_in_channel,
    release_listing_claim,
    claim_listing_for_channel,
    reject_listing_in_channel,
    set_listing_message_id,
    get_channel_placement_prices,
    set_placement_price,
    clear_placement_price,
    get_channel_accrual,
    get_channel_payout_totals,
    payout_breakdown,
    list_recent_users,
    count_users,
    get_root_categories,
    get_subcategories,
    get_category,
    set_channel_paused,
    rename_channel_city,
    mark_channel_messages_deleted,
    end_channel_cooperation,
    get_stats_for_channel,
    get_channel_audit,
    log_action,
    set_mute,
    clear_mute,
    get_mute_until,
    is_muted,
)
from keyboards import (
    kb_moderator_menu,
    kb_moderator_channels,
    kb_channel_moderators,
    kb_moderation,
    kb_moderator_channel,
    kb_confirm_leave,
    kb_back,
    kb_moderator_settings,
    kb_mute_settings,
    kb_placement_prices,
    kb_price_categories,
    kb_user_picker,
    inline_kb,
)
from utils import fsm
from utils import audit
from utils import notify
from handlers.publishing import publish_listing_to_channel, requires_payment
from utils.fsm import S
from utils.validation import parse_price
from utils.common import (
    extract_message_id,
    fmt_price,
    fmt_money,
    listing_card_text,
    listing_post_text,
    photos_to_attachments,
    edit,
    render,
    breadcrumb,
)

logger = logging.getLogger("bot.moderator")

MOD_CRUMB = "🛡 Панель модератора"
OWNER_CRUMB = "👑 Панель владельца"


def _crumb(user_id: int) -> str:
    """Заголовок панели по роли: владелец канала видит «панель владельца».

    Доступ у владельца и модератора одинаковый (владелец — это модератор с
    дополнительными правами), но название не должно занижать роль хозяина канала.
    """
    try:
        return OWNER_CRUMB if is_channel_owner_anywhere(user_id) else MOD_CRUMB
    except Exception:
        logger.exception("Не удалось определить, владелец ли %s", user_id)
        return MOD_CRUMB


def _income_block(channel_id: int) -> str:
    """Доходы и расчёты с админом для статистики владельца.

    Показывается всегда, даже при нулях: владелец должен видеть, что расчёты вообще
    ведутся, и сколько начислено/выплачено — а не пустое место вместо цифр.
    """
    try:
        accrual = get_channel_accrual(channel_id)
        breakdown = accrual.get("breakdown") or payout_breakdown(
            accrual.get("accrued") or 0,
            int(accrual.get("owner_share_percent") or 100),
            int(accrual.get("owner_tax_percent") or 0),
        )
        payouts = get_channel_payout_totals(channel_id)
    except Exception:
        logger.exception("Не удалось посчитать доходы канала %s", channel_id)
        return (
            "\n\n💰 Доходы и выплаты\n"
            "Начислено: — · к выплате: — · выплачено: —\n"
            "Не удалось прочитать данные, попробуйте позже."
        )
    lines = [
        "",
        "",
        "💰 Доходы и выплаты",
        f"Начислено (не выплачено): {fmt_money(breakdown['accrued'])}",
    ]
    if breakdown["tax_percent"]:
        lines.append(
            f"🧾 Налог {breakdown['tax_percent']}%: −{fmt_money(breakdown['tax'])} "
            f"→ база {fmt_money(breakdown['base'])}"
        )
    lines.append(
        f"→ К выплате: {fmt_money(breakdown['payout'])} "
        f"(доля {breakdown['share_percent']}%)"
    )
    lines.append(
        f"Выплачено всего: {fmt_money(payouts['paid'])} "
        f"(выплат: {payouts['count']})"
    )
    if not breakdown["accrued"] and not payouts["count"]:
        lines.append("Платных размещений и выплат пока не было — цифры нулевые.")
    return "\n".join(lines)


def _fmt_listing_card(listing: dict, photos_count: int = 0) -> str:
    return listing_card_text(listing, photos_count, show_seller_id=True)


def _channels(user_id: int) -> list[dict]:
    """Каналы, за которые отвечает пользователь."""
    try:
        return get_moderator_channels(user_id) or []
    except Exception:
        logger.exception("Не удалось получить каналы модератора %s", user_id)
        return []


def _owns(user_id: int, channel_id) -> bool:
    """Точечная проверка: канал действительно принадлежит этому модератору.

    Проверяем по БД, а не по тому, что пришло в payload кнопки или лежит в FSM:
    данные FSM могли устареть, а payload подделывается клиентом.
    """
    if channel_id in (None, ""):
        return False
    try:
        return bool(is_moderator_of(user_id, int(channel_id)))
    except (TypeError, ValueError):
        return False


def _int_tail(payload: str) -> Optional[int]:
    """Число после последнего двоеточия в payload (None, если это не число)."""
    try:
        return int(str(payload).rsplit(":", 1)[-1])
    except (TypeError, ValueError):
        return None


def _resolve_channel(user_id: int, data: dict) -> Optional[int]:
    """Канал, с которым сейчас работает модератор.

    Порядок: выбранный в FSM (если он всё ещё его) → единственный канал.
    None означает «каналов несколько, выбор не сделан» — тогда показываем выбор.
    """
    chosen = data.get("mod_channel_id")
    if _owns(user_id, chosen):
        return int(chosen)
    chans = _channels(user_id)
    if len(chans) == 1:
        return int(chans[0]["channel_id"])
    return None


async def _warn_and_panel(
    user_id: int, api: MaxAPI, msg_id: Optional[str], warning: str, channel_id: Optional[int] = None
) -> None:
    """Плашка с информацией + панель модератора (единый образец)."""
    from handlers import menu as menu_handler

    chans = _channels(user_id)
    active = channel_id or _resolve_channel(user_id, fsm.get_state(user_id)[1])
    await menu_handler.notify_and_render(
        user_id, api, msg_id, warning,
        _panel_text(chans, active or 0, _crumb(user_id)),
        kb_moderator_menu(
            has_multiple_channels=len(chans) > 1,
            is_owner=is_channel_owner(user_id, active) if active else False,
        ),
    )


def _panel_text(chans: list[dict], active_id: int, crumb: str = MOD_CRUMB) -> str:
    """Текст панели: крошка «где я» + список каналов.

    Крошка приходит снаружи (`_crumb`): у владельца канала панель называется
    «панелью владельца».
    """
    lines = [f"{crumb}"]
    for ch in chans:
        mark = "▶️ " if int(ch["channel_id"]) == int(active_id) else "▫️ "
        pause = " (на паузе)" if ch.get("is_paused") else ""
        lines.append(f"{mark}{ch['title']} — {ch['city']}{pause}")
    if len(chans) > 1:
        lines.append("")
        lines.append("Активный канал отмечен ▶️. Сменить канал — кнопкой ниже.")
    return "\n".join(lines)


# ==================== Экраны ====================

async def _deny_channel(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Канал больше не принадлежит модератору — сбрасываем сценарий."""
    logger.warning("Модератор %s потерял доступ к каналу", user_id)
    fsm.set_state(user_id, S.IDLE)
    from handlers import menu as menu_handler

    await menu_handler.show_warning_with_menu(
        user_id, api, msg_id,
        "⚠️  Этот канал больше тебе не доступен. Открой панель заново.",
    )


def get_chat_title(channel_id: int) -> str:
    """Название канала для уведомлений (без падения, если канала нет)."""
    try:
        ch = get_channel(channel_id)
        return ch["title"] if ch else str(channel_id)
    except Exception:
        logger.exception("Не удалось получить канал %s", channel_id)
        return str(channel_id)


async def _render_channel_picker(
    user_id: int, api: MaxAPI, msg_id: Optional[str], chans: list[dict]
) -> None:
    await render(
        user_id, api, msg_id,
        f"{breadcrumb(_crumb(user_id), '🔀 Смена канала')}\n\nВыбери канал, с которым работаешь:",
        kb_moderator_channels(chans),
    )


async def _render_panel(
    user_id: int, api: MaxAPI, msg_id: Optional[str], chans: list[dict], active_id: int
) -> None:
    await render(
        user_id, api, msg_id,
        _panel_text(chans, active_id, _crumb(user_id)),
        kb_moderator_menu(
            has_multiple_channels=len(chans) > 1,
            is_owner=is_channel_owner(user_id, active_id),
        ),
    )


async def _render_moderator_picker_for_owner(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """Владелец канала выбирает модератора из последних подключившихся.

    Тот же мотив, что и в админке: `user_id` в MAX в личке не посмотреть, а ника
    у людей нет. Ручной ввод остаётся отдельной кнопкой.
    """
    limit = 10
    users = list_recent_users(limit)
    total = count_users()
    text = (
        f"{breadcrumb(_crumb(user_id), '👥 Модераторы канала')}\n\n"
        "Кого назначить модератором? Выбери из последних подключившихся.\n"
    )
    if users:
        text += f"Показаны {len(users)} из {total}.\n"
    else:
        text += "Пока никто не писал боту — попроси человека нажать «Начать».\n"
    text += (
        "\nМодератор проверяет объявления этого канала и получает уведомления о новых."
        "\nЕсли нужного человека нет в списке — попроси его нажать «Начать»: он появится"
        " здесь первым."
    )
    await edit(
        msg_id, api, text,
        kb_user_picker(users, "mod_team_pick", "mod_team_add_manual", "mod_team"),
    )


async def _assign_moderator_by_owner(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int, target: int
) -> None:
    """Назначает модератора канала, выбранного кнопкой (с теми же проверками)."""
    if target == user_id:
        await render(
            user_id, api, msg_id,
            "Ты владелец канала — доступ уже есть по умолчанию.",
            kb_back(),
        )
        return
    if not get_user(target):
        await render(
            user_id, api, msg_id,
            "❌ Этот пользователь ещё не открывал бота. Попроси его нажать «Начать» "
            "в профиле бота — после этого он появится в списке.",
            kb_back(),
        )
        return
    assign_moderator(target, channel_id)
    log_action(user_id, audit.ACTION_MOD_ASSIGN, "user", target, channel_id)
    await _notify_new_moderator(api, target, channel_id)
    await _render_channel_moderators(user_id, api, msg_id, channel_id)


async def _render_channel_moderators(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """Экран управления модераторами канала (только для владельца)."""
    info = get_channel_moderators(channel_id)
    owner_id = info.get("owner_user_id")
    owner_line = (
        f"👑 Владелец: {info.get('owner_username') or owner_id}"
        if owner_id
        else "👑 Владелец не назначен (назначить может админ)"
    )
    mods = info.get("moderators") or []
    text = (
        f"{breadcrumb(_crumb(user_id), '👥 Модераторы канала')}\n"
        f"{owner_line}\n\nНазначенных модераторов: {len(mods)}"
    )
    if mods:
        text += "\nНажми на модератора, чтобы снять его."
    else:
        text += "\nПока никого — добавь кнопкой ниже."
    await render(user_id, api, msg_id, text, kb_channel_moderators(mods))


async def _render_mute_screen(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """Экран тихого режима модератора канала."""
    text = (
        f"{breadcrumb(_crumb(user_id), '⚙️ Настройки', '🔕 Уведомления')}\n\n"
        f"Канал: «{get_chat_title(channel_id)}»\n"
        f"{notify.mute_status_text(user_id, channel_id)}\n\n"
        "На сколько выключить уведомления?"
    )
    await render(
        user_id, api, msg_id, text,
        kb_mute_settings("mod_mute", "mod_settings", is_muted(user_id, channel_id)),
    )


async def _apply_mute(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int, payload: str
) -> None:
    """Включает или выключает тихий режим по согласованным правилам."""
    try:
        hours = int(payload.split(":", 1)[1])
    except ValueError:
        return

    if hours > 0:
        set_mute(user_id, channel_id, hours)
        log_action(
            user_id, audit.ACTION_QUIET_ON, "channel", channel_id, channel_id,
            details=f"тихий режим {hours} ч",
        )
        if not is_channel_owner(user_id, channel_id):
            # Модератор обязан сообщить владельцу; владелец выключает уведомления только себе.
            owner_id = (get_channel_moderators(channel_id) or {}).get("owner_user_id")
            if owner_id:
                await notify.notify_owner_about_mute(
                    api, owner_id, user_id, channel_id, get_mute_until(user_id, channel_id)
                )
    else:
        clear_mute(user_id, channel_id)
        log_action(user_id, audit.ACTION_QUIET_OFF, "channel", channel_id, channel_id)

    await _render_mute_screen(user_id, api, msg_id, channel_id)


async def _deny_owner(user_id: int, api: MaxAPI, msg_id: Optional[str]) -> None:
    """Настройки канала и управление модераторами — только для владельца канала."""
    logger.warning("Пользователь %s пытался менять настройки чужого канала", user_id)
    await _warn_and_panel(
        user_id, api, msg_id,
        "Это доступно только владельцу канала. Ты можешь проверять объявления.",
    )


async def _notify_new_moderator(api: MaxAPI, target_user_id: int, channel_id: int) -> None:
    try:
        await notify.send_service(
            api, target_user_id,
            (
                f"🛡 Тебя назначили модератором канала «{get_chat_title(channel_id)}».\n\n"
                "Открой панель модератора кнопкой ниже."
            ),
            keyboard=inline_kb([
                [("🛡 Открыть панель", "mod_open"), ("✅  ОК", "dismiss")]
            ]),
        )
    except Exception:
        logger.exception("Не удалось уведомить модератора %s", target_user_id)


async def _notify_removed_moderator(api: MaxAPI, target_user_id: int, channel_id: int) -> None:
    try:
        # Эфемерная плашка: уведомление, а не экран с действиями
        await notify.send_warning(
            api, target_user_id,
            f"Права модератора канала «{get_chat_title(channel_id)}» сняты владельцем.",
        )
    except Exception:
        logger.exception("Не удалось уведомить снятого модератора %s", target_user_id)


async def _show_next(user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int) -> None:
    pending = get_listings_for_moderation(channel_id, limit=1)
    if not pending:
        fsm.update_data(user_id, current_listing_id=None, current_channel_id=None)
        fsm.set_state(user_id, S.IDLE)
        await _warn_and_panel(
            user_id, api, msg_id, "📋 Модерация\n\nОчередь пуста. Отдыхай! ☕", channel_id
        )
        return
    listing = pending[0]
    photos = get_listing_photos(listing["listing_id"])
    text = f"{breadcrumb(_crumb(user_id), '📋 Модерация')}\n\n" + _fmt_listing_card(listing, len(photos))
    attachments = photos_to_attachments(photos) + [kb_moderation()]
    fsm.update_data(
        user_id,
        current_listing_id=listing["listing_id"],
        current_channel_id=channel_id,
    )
    fsm.set_state(user_id, "mod_moderating")
    await render(user_id, api, msg_id, text, attachments=attachments)


async def _render_channel_card(user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int) -> None:
    ch = get_channel(channel_id)
    if not ch:
        return
    is_owner = is_channel_owner(user_id, channel_id)
    status = "⏸ Пауза" if ch["is_paused"] else "🟢  Активен"
    text = (
        f"{breadcrumb(_crumb(user_id), '📢 Мой канал')}\n\n"
        f"📢  {ch['city']}\n"
        f"📣  Канал в MAX: {ch['title']}\n"
        f"📊  Статус: {status}\n"
        f"🎭 Твоя роль: {'владелец канала' if is_owner else 'модератор'}"
    )
    if ch.get("pause_reason"):
        text += f"\n💬  Причина паузы: {ch['pause_reason']}"
    prices = get_channel_placement_prices(channel_id) if is_owner else []
    if prices:
        text += f"\n💳 Платных разделов: {len(prices)}"
    if not is_owner:
        text += "\n\nНастройки канала меняет владелец."
    await render(
        user_id, api, msg_id, text,
        kb_moderator_channel(
            is_owner,
            paid_sections=bool(is_owner),
            is_paused=bool(ch.get("is_paused")),
        ),
    )


# ==================== Платные разделы канала (владелец) ====================

async def _render_placement_prices(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int
) -> None:
    """Список платных разделов: цена и название, тап по строке — снять плату."""
    if not is_channel_owner(user_id, channel_id):
        await _deny_owner(user_id, api, msg_id)
        return
    ch = get_channel(channel_id) or {}
    prices = get_channel_placement_prices(channel_id)
    text = (
        f"{breadcrumb(_crumb(user_id), '📢 Мой канал', '💳 Платные разделы')}\n\n"
        f"Канал: «{ch.get('title') or channel_id}»\n"
    )
    if prices:
        text += f"Платных разделов: {len(prices)}\n"
        for p in prices:
            name = " ".join(x for x in (p.get("emoji"), p.get("name")) if x) or f"#{p['category_id']}"
            text += f"• {p['price']:g} ₽ — {name}\n"
    else:
        text += "Пока размещение везде бесплатное.\n"
    text += (
        "\nЦена задаётся на раздел, подкатегорию или корневую категорию — "
        "и действует на всё, что внутри.\n"
        "Продавец платит после проверки модератором, деньги приходят администратору."
    )
    # Владельцу видно, сколько уже начислено и сколько к выплате — это его заработок
    try:
        accrual = get_channel_accrual(channel_id)
        if accrual.get("accrued"):
            breakdown = accrual.get("breakdown") or payout_breakdown(
                accrual["accrued"],
                int(accrual.get("owner_share_percent") or 100),
                int(accrual.get("owner_tax_percent") or 0),
            )
            text += f"\n\n💰 Начислено: {fmt_money(breakdown['accrued'])}"
            if breakdown["tax_percent"]:
                # Показываем налог отдельной строкой: владелец должен видеть, куда ушли 6%
                text += (
                    f"\n🧾 Налог {breakdown['tax_percent']}%: "
                    f"−{fmt_money(breakdown['tax'])} → база {fmt_money(breakdown['base'])}"
                )
            text += (
                f"\n➡️ К выплате тебе: {fmt_money(breakdown['payout'])} "
                f"({breakdown['share_percent']}%"
                + (f", налог удержан" if breakdown["tax_percent"] else "")
                + ")"
            )
            if breakdown["tax_percent"]:
                text += "\nКак считается выплата — в гайде: /guide (раздел 6)"
    except Exception:
        logger.exception("Не удалось показать начисления каналу %s", channel_id)
    await render(user_id, api, msg_id, text, kb_placement_prices(prices))


async def _render_price_categories(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int, path: list[int]
) -> None:
    """Спуск по дереву категорий, чтобы задать цену конкретному разделу."""
    if not path:
        categories = get_root_categories()
        node = None
    else:
        node = get_category(path[-1])
        categories = get_subcategories(path[-1])
    parts = [_crumb(user_id), "📢 Мой канал", "💳 Платные разделы"]
    if node:
        parts.append(" ".join(x for x in (node.get("emoji"), node.get("name")) if x))
    text = f"{breadcrumb(*parts)}\n\n"
    if categories:
        text += "Выбери раздел — или задай цену на этот уровень:"
    else:
        text += "Подкатегорий нет — можно задавать цену на этот раздел."
    kb = kb_price_categories(categories, can_pick=bool(node))
    await render(user_id, api, msg_id, text, kb)


async def _render_price_prompt(
    user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int, category_id: int
) -> None:
    """Ввод цены за размещение в выбранном разделе."""
    if not is_channel_owner(user_id, channel_id):
        await _deny_owner(user_id, api, msg_id)
        return
    category = get_category(category_id) or {}
    name = " ".join(x for x in (category.get("emoji"), category.get("name")) if x) or f"#{category_id}"
    fsm.set_state(user_id, S.MOD_PLACE_PRICE)
    fsm.update_data(
        user_id, channel_id=channel_id, price_category_id=category_id, price_path=None
    )
    await render(
        user_id, api, msg_id,
        f"{breadcrumb(_crumb(user_id), '📢 Мой канал', '💳 Платные разделы', name)}\n\n"
        "Сколько стоит размещение одного объявления в этом разделе?\n"
        "Напиши число в рублях, например 200 или 200,50. "
        "Чтобы сделать раздел бесплатным — 0.",
        kb_back(),
    )


async def _set_price_from_text(
    user_id: int, api: MaxAPI, msg_id: Optional[str], text: str, data: dict
) -> None:
    """Проверяет и сохраняет цену, введённую владельцем канала."""
    channel_id = data.get("channel_id")
    category_id = data.get("price_category_id")
    if not channel_id or not category_id:
        fsm.set_state(user_id, S.IDLE)
        await _render_channel_card(user_id, api, msg_id, channel_id or 0)
        return
    if not is_channel_owner(user_id, channel_id):
        await _deny_owner(user_id, api, msg_id)
        return
    price, error = parse_price(text)
    if error or price is None:
        await edit(
            msg_id, api,
            f"❌ {error or 'Нужно число, например 200 (или 0 — бесплатно).'}",
            kb_back(),
        )
        return

    if price == 0:
        clear_placement_price(channel_id, category_id)
        log_action(
            user_id, audit.ACTION_PLACEMENT_PRICE, "channel", channel_id, channel_id,
            details=f"раздел #{category_id}: бесплатно",
        )
    else:
        set_placement_price(channel_id, category_id, price)
        log_action(
            user_id, audit.ACTION_PLACEMENT_PRICE, "channel", channel_id, channel_id,
            details=f"раздел #{category_id}: {price} ₽",
        )
    fsm.set_state(user_id, S.IDLE)
    fsm.update_data(user_id, price_category_id=None, price_path=None)
    await _render_placement_prices(user_id, api, msg_id, channel_id)


async def _leave_cooperation(user_id: int, api: MaxAPI, msg_id: Optional[str], channel_id: int) -> None:
    ch = get_channel(channel_id)
    if not ch:
        return

    mark_channel_messages_deleted(channel_id)
    end_channel_cooperation(channel_id, user_id)
    log_action(user_id, audit.ACTION_CHANNEL_LEAVE, "channel", channel_id, channel_id)

    # Попытка выйти из канала
    try:
        await api.leave_chat(channel_id)
    except Exception:
        logger.exception("Не удалось выйти из канала %s", channel_id)
        try:
            await notify.send_warning(
                api, user_id,
                "⚠️  Не удалось автоматически покинуть канал. Удали бота вручную.",
            )
        except Exception:
            pass

    # Уведомление админу
    if ADMIN_USER_ID:
        try:
            await notify.send_warning(
                api, ADMIN_USER_ID,
                f"⚠️  Канал «{ch['title']}» отказался от сотрудничества. "
                "Город удалён из каталога.",
            )
        except Exception:
            logger.exception("Не удалось уведомить админа")

    from handlers import menu as menu_handler

    await menu_handler.show_warning_with_menu(
        user_id, api, msg_id,
        "❌ Сотрудничество прекращено. Спасибо за работу!",
    )


# ==================== Обработка callback ====================

async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    state, data, fsm_msg_id = fsm.get_state(user_id)
    msg_id = fsm_msg_id

    chans = _channels(user_id)

    # === ВХОД В ПАНЕЛЬ И ВЫБОР КАНАЛА ===
    if payload in ("mod_open", "mod_menu", "mod_switch"):
        if not chans:
            from handlers import menu as menu_handler

            await menu_handler.show_warning_with_menu(
                user_id, api, msg_id,
                "🛡 Панель модератора\n\nУ тебя пока нет привязанных каналов.\n"
                "Попроси администратора назначить тебя модератором канала.",
            )
            return
        active = _resolve_channel(user_id, data)
        if payload == "mod_switch" or active is None:
            await _render_channel_picker(user_id, api, msg_id, chans)
            return
        fsm.update_data(user_id, mod_channel_id=active)
        await _render_panel(user_id, api, msg_id, chans, active)
        return

    if payload.startswith("mod_ch:"):
        try:
            chosen = int(payload.split(":", 1)[1])
        except ValueError:
            return
        # Права проверяем по БД: в кнопке может быть любой channel_id.
        if not _owns(user_id, chosen):
            logger.warning("Модератор %s запросил чужой канал %s", user_id, chosen)
            await render(user_id, api, msg_id, "Этот канал тебе не принадлежит.", kb_back())
            return
        fsm.update_data(user_id, mod_channel_id=chosen, current_channel_id=None)
        await _render_panel(user_id, api, msg_id, chans, chosen)
        return

    # Для всех остальных действий канал обязателен
    channel_id = _resolve_channel(user_id, data)
    if channel_id is None:
        if chans:
            await _render_channel_picker(user_id, api, msg_id, chans)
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
            f"{breadcrumb(_crumb(user_id), '📊 Статистика')}\n\n"
            f"⏳ На модерации: {stats['pending']}\n"
            f"🟢  Активных: {stats['active']}\n"
            f"🔴  Продано: {stats['sold']}\n"
            f"⚫ Отклонено: {stats['rejected']}"
        )
        if is_channel_owner(user_id, channel_id):
            text += _income_block(channel_id)
        # Статистика — экран верхнего уровня панели, поэтому «Назад» ведёт в панель,
        # а не на карточку канала (иначе выглядит как провал на уровень вглубь)
        await edit(msg_id, api, text, inline_kb([[("⬅️  Назад", "mod_menu")]]))
        return

    # === МОЙ КАНАЛ ===
    if payload == "mod_channel":
        await _render_channel_card(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_channel_pause":
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        fsm.set_state(user_id, S.MOD_PAUSE_REASON)
        fsm.update_data(user_id, channel_id=channel_id)
        await edit(
            msg_id, api,
            "Напиши причину паузы (её увидит только админ):",
            kb_back(),
        )
        return

    if payload == "mod_channel_resume":
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        set_channel_paused(channel_id, False, reason=None)
        log_action(
            user_id, audit.ACTION_CHANNEL_PAUSE, "channel", channel_id, channel_id,
            details="пауза снята",
        )
        logger.info("Канал %s снят с паузы владельцем %s", channel_id, user_id)
        await _render_channel_card(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_channel_rename":
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        fsm.set_state(user_id, S.MOD_CH_RENAME)
        fsm.update_data(user_id, channel_id=channel_id)
        await edit(msg_id, api,
                   "Введи название города в системе (например, «Москва»).\n"
                   "Его увидят покупатели и продавцы; название канала в MAX "
                   "останется как есть.", kb_back())
        return

    # === ПЛАТНЫЕ РАЗДЕЛЫ КАНАЛА ===
    if payload == "mod_prices":
        await _render_placement_prices(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_price_add":
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        fsm.update_data(user_id, price_path=[], channel_id=channel_id)
        await _render_price_categories(user_id, api, msg_id, channel_id, [])
        return

    if payload.startswith("mod_price_cat:"):
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        try:
            category_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        path = list(data.get("price_path") or [])
        path.append(category_id)
        fsm.update_data(user_id, price_path=path)
        await _render_price_categories(user_id, api, msg_id, channel_id, path)
        return

    if payload == "mod_price_pick":
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        path = list(data.get("price_path") or [])
        if path:
            await _render_price_prompt(user_id, api, msg_id, channel_id, path[-1])
        return

    if payload == "mod_price_up":
        path = list(data.get("price_path") or [])
        if path:
            path.pop()
        fsm.update_data(user_id, price_path=path)
        await _render_price_categories(user_id, api, msg_id, channel_id, path)
        return

    if payload.startswith("mod_price_del:"):
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        try:
            category_id = int(payload.split(":", 1)[1])
        except ValueError:
            return
        clear_placement_price(channel_id, category_id)
        log_action(
            user_id, audit.ACTION_PLACEMENT_PRICE, "channel", channel_id, channel_id,
            details=f"раздел #{category_id}: плата снята",
        )
        await _render_placement_prices(user_id, api, msg_id, channel_id)
        return

    if payload == "mod_channel_leave":
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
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
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        await _leave_cooperation(user_id, api, msg_id, channel_id)
        return

    # === МОДЕРАТОРЫ КАНАЛА (только владелец канала) ===
    if (
        payload in ("mod_team", "mod_team_add", "mod_team_add_manual")
        or payload.startswith("mod_team_del:")
        or payload.startswith("mod_team_pick:")
    ):
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        if payload == "mod_team":
            await _render_channel_moderators(user_id, api, msg_id, channel_id)
            return
        if payload == "mod_team_add":
            await _render_moderator_picker_for_owner(user_id, api, msg_id, channel_id)
            return
        if payload == "mod_team_add_manual":
            fsm.set_state(user_id, S.MOD_TEAM_ADD)
            fsm.update_data(user_id, mod_channel_id=channel_id)
            await edit(
                msg_id, api,
                "Пришли user_id или @username нового модератора.\n"
                "Он должен хотя бы раз открыть бота — иначе не получит уведомление.",
                kb_back(),
            )
            return
        if payload.startswith("mod_team_pick:"):
            target = _int_tail(payload)
            if target is None:
                return
            await _assign_moderator_by_owner(user_id, api, msg_id, channel_id, target)
            return
        try:
            target = int(payload.split(":", 1)[1])
        except ValueError:
            return
        if remove_moderator(target, channel_id):
            log_action(user_id, audit.ACTION_MOD_REMOVE, "user", target, channel_id)
            await _notify_removed_moderator(api, target, channel_id)
            await _render_channel_moderators(user_id, api, msg_id, channel_id)
        else:
            await render(
                user_id, api, msg_id,
                "Владельца канала снять нельзя — у него доступ по определению.",
                kb_back(),
            )
        return

    # === ЖУРНАЛ КАНАЛА (только владелец) ===
    if payload == "mod_audit":
        if not is_channel_owner(user_id, channel_id):
            await _deny_owner(user_id, api, msg_id)
            return
        rows = get_channel_audit(channel_id, limit=10)
        if not rows:
            await _warn_and_panel(
                user_id, api, msg_id, "📜 По этому каналу пока нет записей.", channel_id
            )
            return
        await render(
            user_id, api, msg_id,
            f"{breadcrumb(_crumb(user_id), '📜 Журнал канала')}\n\n" + audit.format_log(rows),
            # Журнал открывается из карточки «Мой канал» — туда и возвращаем
            inline_kb([[("⬅️  Назад", "mod_channel")]]),
        )
        return

    if payload == "mod_settings":
        await edit(msg_id, api, "⚙️  Настройки модератора", kb_moderator_settings())
        return

    # === УВЕДОМЛЕНИЯ И ТИХИЙ РЕЖИМ ===
    if payload == "mod_notify":
        await _render_mute_screen(user_id, api, msg_id, channel_id)
        return

    if payload.startswith("mod_mute:"):
        await _apply_mute(user_id, api, msg_id, channel_id, payload)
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

    # Платный раздел: пост выйдет после оплаты, а пока объявление ждёт продавца
    gate = await requires_payment(api, listing, channel_id, user_id)
    if gate["needed"]:
        await edit(
            msg_id, api,
            f"✅ Объявление «{listing['title']}» одобрено.\n\n"
            f"💳 Размещение в этом разделе платное: {gate['price']} ₽.\n"
            "Продавец получил заявку на оплату — объявление появится в канале "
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

    try:
        # Эфемерная плашка: результат модерации, его не нужно хранить в чате
        await notify.send_warning(
            api, listing["seller_id"],
            f"✅ Твоё объявление «{listing['title']}» одобрено и опубликовано.",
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

    channel_id = _resolve_channel(user_id, data)

    if state == S.MOD_PAUSE_REASON:
        if len(text) < 3:
            await edit(msg_id, api, "❌ Слишком короткая причина. Ещё раз:", kb_back())
            return
        ch_id = data.get("channel_id") or channel_id
        if not is_channel_owner(user_id, ch_id):
            await _deny_owner(user_id, api, msg_id)
            return
        set_channel_paused(ch_id, True, reason=text)
        log_action(user_id, audit.ACTION_CHANNEL_PAUSE, "channel", ch_id, ch_id, details=text)
        if ADMIN_USER_ID:
            try:
                # Эфемерная плашка: удалится при следующем действии админа
                await notify.send_warning(
                    api, ADMIN_USER_ID,
                    f"⚠️  Канал «{get_chat_title(ch_id)}» поставлен на паузу. "
                    f"Причина: {text}",
                )
            except Exception:
                logger.exception("Не удалось уведомить админа о паузе канала")
        fsm.set_state(user_id, S.IDLE)
        await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if state == S.MOD_CH_RENAME:
        if len(text) < 2:
            await edit(msg_id, api, "❌ Слишком короткое. Ещё раз:", kb_back())
            return
        ch_id = data.get("channel_id") or channel_id
        if not is_channel_owner(user_id, ch_id):
            await _deny_owner(user_id, api, msg_id)
            return
        # Меняем системное имя («Москва»), а не название канала в MAX: в каталоге
        # и в объявлениях люди видят именно его
        rename_channel_city(ch_id, text)
        log_action(user_id, audit.ACTION_CHANNEL_RENAME, "channel", ch_id, ch_id, details=text)
        fsm.set_state(user_id, S.IDLE)
        await _render_channel_card(user_id, api, msg_id, ch_id)
        return

    if state == S.MOD_PLACE_PRICE:
        await _set_price_from_text(user_id, api, msg_id, text, data)
        return

    if state == S.MOD_TEAM_ADD:
        from models import resolve_user_reference

        try:
            target = resolve_user_reference(text)
        except Exception:
            logger.exception("Не удалось найти пользователя по «%s»", text)
            target = None
        if not target:
            await edit(
                msg_id, api,
                "❌ Не нашёл такого пользователя.\n\n"
                "Пришли id числом или @username. Если человек ещё не писал боту, "
                "попроси его нажать «Начать» — тогда бот узнает его id сам.",
                kb_back(),
            )
            return
        ch_id = data.get("mod_channel_id") or channel_id
        if not is_channel_owner(user_id, ch_id):
            await _deny_owner(user_id, api, msg_id)
            return
        if target == user_id:
            fsm.set_state(user_id, S.IDLE)
            await render(
                user_id, api, msg_id,
                "Ты владелец канала — доступ уже есть по умолчанию.",
                kb_back(),
            )
            return
        if not get_user(target):
            await edit(
                msg_id, api,
                "❌ Этот пользователь ещё не открывал бота. Попроси его нажать «Начать» "
                "в профиле бота и пришли user_id снова.",
                kb_back(),
            )
            return
        assign_moderator(target, ch_id)
        log_action(user_id, audit.ACTION_MOD_ASSIGN, "user", target, ch_id)
        fsm.set_state(user_id, S.IDLE)
        await _notify_new_moderator(api, target, ch_id)
        await _render_channel_moderators(user_id, api, msg_id, ch_id)
        return

    if state == S.MOD_REJECT_REASON:
        if len(text) < 3:
            await edit(msg_id, api, "❌ Слишком короткая причина. Ещё раз:", kb_back())
            return
        listing_id = data.get("current_listing_id")
        ch_id = data.get("current_channel_id") or channel_id
        # Отклонять объявление можно только в своём канале.
        if not _owns(user_id, ch_id):
            await _deny_channel(user_id, api, msg_id)
            return
        if listing_id:
            listing = get_listing(listing_id)
            reject_listing_in_channel(listing_id, ch_id, text, user_id)
            log_action(user_id, audit.ACTION_REJECT, "listing", listing_id, ch_id, details=text)
            if listing:
                try:
                    # Эфемерная плашка: причина читается до следующего действия
                    await notify.send_warning(
                        api, listing["seller_id"],
                        f"❌ Твоё объявление «{listing['title']}» отклонено.\n"
                        f"Причина: {text}",
                    )
                except Exception:
                    logger.exception("Не удалось уведомить продавца")
        fsm.set_state(user_id, S.IDLE)
        await _show_next(user_id, api, msg_id, ch_id)
        return
