"""Построители inline-клавиатур для MAX. Лимиты: 210 кнопок, 30 рядов, 7 в ряду."""
from typing import Optional

from config import MAX_CATEGORY_LEVELS, WEBHOOK_URL

MAX_BUTTONS_PER_ROW = 7
MAX_ROWS = 30


def _cap(items, service_rows: int = 2, per_row: int = 1):
    """Обрезает список элементов так, чтобы общее число рядов не превышало MAX_ROWS."""
    max_items = (MAX_ROWS - service_rows) * per_row
    return items[:max_items]


def inline_kb(rows: list) -> dict:
    """
    rows = [
        [("Текст кнопки", "callback_payload"), ...],
        [[{...готовая кнопка-ссылка...}], ...],
    ]
    Возвращает объект для поля attachments (inline_keyboard).

    Элемент ряда — либо пара (текст, payload), либо готовый словарь кнопки: ссылки
    в MAX задаются полем `url`, и через пару их не выразить.
    """
    buttons = []
    for row in rows:
        row_buttons = []
        for item in row:
            if isinstance(item, dict):
                row_buttons.append(item)
                continue
            text, payload = item
            row_buttons.append({"type": "callback", "text": text, "payload": payload})
        buttons.append(row_buttons)
    return {
        "type": "inline_keyboard",
        "payload": {"buttons": buttons},
    }


def kb_cities_toggle(cities: list[dict], selected_ids: list[int]) -> dict:
    """Клавиатура выбора городов с переключателями (для продавца)."""
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for ch in _cap(cities, per_row=2):
        mark = "✅" if ch["channel_id"] in selected_ids else "☐"
        row.append((f"{mark} {ch['city']}", f"sel_city:{ch['channel_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("➡️  Далее", "cities_done"), ("⬅️  Назад", "cancel")])
    return inline_kb(rows)


def kb_categories(categories: list[dict], prefix: str = "cat") -> dict:
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for c in _cap(categories, per_row=2):
        text = f"{c['emoji'] or ''} {c['name']}".strip()
        row.append((text, f"{prefix}:{c['category_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("⬅️  Назад", "back")])
    return inline_kb(rows)


def kb_categories_with_search(categories: list[dict], city_id: int) -> dict:
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for c in _cap(categories, per_row=2):
        text = f"{c['emoji'] or ''} {c['name']}".strip()
        row.append((text, f"buyer_cat:{c['category_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("🔍 Поиск по словам", "buyer_search"), ("⬅️  Назад", "buyer_change_city")])
    rows.append([("🏠 В главное меню", "start_menu")])
    return inline_kb(rows)


def kb_cities_for_buyer(cities: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for ch in _cap(cities, per_row=3):
        row.append((ch["city"], f"buyer_city:{ch['channel_id']}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("🔍 Поиск по словам", "buyer_search")])
    rows.append([("⬅️  Назад", "start_menu")])
    return inline_kb(rows)


def kb_listing_preview() -> dict:
    return inline_kb([
        [("✅ Опубликовать", "listing_publish")],
        [("✏️  Изменить", "listing_edit"), ("❌ Отмена", "listing_cancel")],
    ])


def kb_listing_manage(
    listing_id: int, promotion: bool = False, pay_payment_id: Optional[int] = None
) -> dict:
    rows: list[list[tuple[str, str]]] = [
        [("✏️  Редактировать", f"editf_menu:{listing_id}"), ("🗑 Удалить", f"mydel:{listing_id}")],
        [("✅ Продано", f"mysold:{listing_id}")],
    ]
    if pay_payment_id:
        # Объявление одобрено, но ждёт оплаты размещения — путь к оплате всегда под рукой
        rows.insert(0, [("💳 Оплатить размещение", f"pay:{pay_payment_id}")])
    if promotion:
        rows.insert(0, [("🔥 Выделить объявление", f"promo_menu:{listing_id}")])
    rows.append([("⬅️  К списку", "my_listings")])
    return inline_kb(rows)


def kb_promo_durations(listing_id: int, prices: dict) -> dict:
    """Сроки продвижения: подпись кнопки уже содержит цену."""
    rows: list[list[tuple[str, str]]] = [
        [(f"⬆️ {days} дн. — {price} ₽", f"promo:{listing_id}:{days}")]
        for days, price in sorted(prices.items())
    ]
    rows.append([("⬅️  Назад", f"myedit:{listing_id}")])
    return inline_kb(rows)


def kb_payments(payments: list[dict]) -> dict:
    """Заявки на оплату: продвижение объявления или размещение в канале (админ)."""
    rows: list[list[tuple[str, str]]] = []
    for p in _cap(payments):
        title = p.get("listing_title") or f"объявление #{p.get('listing_id')}"
        mark = "📢 " if (p.get("kind") or "promotion") == "placement" else ""
        rows.append([(f"💰 {mark}{title} · {p.get('amount')} ₽"[:60], f"admin_pay:{p['payment_id']}")])
    rows.append([("🧾 Все оплаты", "admin_paylog")])
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def _log_amount(value) -> str:
    """Сумма без лишних нулей: 792.00 → 792, 12.50 → 12.50."""
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    return f"{number:.0f}" if number == int(number) else f"{number:.2f}"


def _log_when(row: dict) -> str:
    created = row.get("paid_at") or row.get("created_at")
    return created.strftime("%d.%m") if hasattr(created, "strftime") else "—"


def _log_what(row: dict) -> str:
    kind = row.get("kind") or "promotion"
    if kind == "pin":
        return "закреп в канале"
    if kind == "placement":
        return "размещение"
    return "выделение"


def _log_status(row: dict) -> str:
    status = row.get("status") or "pending"
    if status == "succeeded":
        return "✅ оплачено"
    if status in ("canceled", "failed"):
        return "⚪ отменено"
    return "⏳ ждёт оплаты"


def payment_log_line(row: dict) -> str:
    """Строка таблицы оплат для текста сообщения: дата, сумма, услуга, статус, почта.

    Время не выводим: для чеков оно не нужно, а без него строка заметно короче и
    целиком влезает в кнопку — раньше MAX обрезал подписи на «выделени…».
    После даты стоит 📧 (адрес есть) или 📭 (адреса нет) — видно с одного взгляда.
    """
    mail = "📧" if row.get("email") else "📭"
    return (
        f"{_log_when(row)} {mail} · {_log_amount(row.get('amount'))} ₽ · "
        f"{_log_what(row)} · {_log_status(row)} · {row.get('email') or '—'}"
    )


def payment_log_button(row: dict) -> str:
    """Короткая подпись кнопки-строки: дата с признаком почты и сумма."""
    mail = "📧" if row.get("email") else "📭"
    return f"{_log_when(row)} {mail} · {_log_amount(row.get('amount'))} ₽ · {_log_what(row)}"


def kb_payments_log(rows: list[dict], offset: int = 0, page_size: int = 8) -> dict:
    """Таблица оплат: строка — заявка, плюс листание и возврат к заявкам."""
    buttons: list[list[tuple[str, str]]] = []
    for row in rows:
        label = payment_log_button(row)
        buttons.append([(label[:64], f"admin_pay:{row['payment_id']}")])
    nav: list[tuple[str, str]] = []
    if offset > 0:
        nav.append(("⬅️  Новее", f"admin_paylog:{max(0, offset - page_size)}"))
    if len(rows) == page_size:
        nav.append(("Старее ➡️", f"admin_paylog:{offset + page_size}"))
    if nav:
        buttons.append(nav)
    buttons.append([("⬅️  К заявкам", "admin_payments")])
    return inline_kb(buttons)


def kb_payment_card(payment_id: int) -> dict:
    """Карточка оплаты: только просмотр.

    Кнопки «Подтвердить» и «Отклонить» убраны: пока интеграции с ЮKassa не было,
    админ включал услугу руками, теперь статус приходит от провайдера — ручное
    подтверждение только путало (можно было «подтвердить» неоплаченную заявку).
    """
    return inline_kb([
        [("⬅️  К заявкам", "admin_payments")],
        [("🧾 Все оплаты", "admin_paylog")],
    ])


def kb_payout_channels(rows: list[dict]) -> dict:
    """Каналы с невыплаченными начислениями (админ)."""
    buttons: list[list[tuple[str, str]]] = []
    for row in _cap(rows):
        label = f"📢 {row.get('title') or row['channel_id']} — {row.get('accrued')} ₽"
        buttons.append([(label[:60], f"admin_payout:{row['channel_id']}")])
    buttons.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(buttons)


def kb_payout_card(channel_id: int, has_debt: bool, tax_percent: int = 0) -> dict:
    rows: list[list[tuple[str, str]]] = [[("✏️  Доля владельца", f"admin_payout_pct:{channel_id}")]]
    if has_debt:
        rows.append([("✅ Выплатить (отметить)", f"admin_payout_pay:{channel_id}")])
    # Налог удерживается из начислений до расчёта с владельцем
    tax_label = (
        "🧾 Не удерживать налог (владелец платит сам)"
        if tax_percent
        else "🧾 Удерживать налог 6% из начислений"
    )
    rows.append([(tax_label, f"admin_payout_tax:{channel_id}")])
    rows.append([("📜 История выплат", f"admin_payout_hist:{channel_id}")])
    rows.append([("⬅️  К каналам", "admin_payouts")])
    return inline_kb(rows)


def kb_payout_history(channel_id: int) -> dict:
    return inline_kb([[("⬅️  Назад", f"admin_payout:{channel_id}")]])


def kb_placement_prices(prices: list[dict]) -> dict:
    """Платные разделы канала: цена + название, тап — снять плату (владелец канала)."""
    rows: list[list[tuple[str, str]]] = []
    for p in _cap(prices):
        name = " ".join(x for x in (p.get("emoji"), p.get("name")) if x) or f"раздел #{p['category_id']}"
        rows.append([(f"🗑 {p['price']:g} ₽ — {name}"[:60], f"mod_price_del:{p['category_id']}")])
    rows.append([("➕ Добавить раздел", "mod_price_add")])
    rows.append([("⬅️  В меню", "mod_menu")])
    return inline_kb(rows)


def kb_price_categories(categories: list[dict], can_pick: bool = False) -> dict:
    """Выбор раздела для цены: спуск по дереву категорий."""
    rows: list[list[tuple[str, str]]] = []
    if can_pick:
        rows.append([("✅ Взять этот раздел", "mod_price_pick")])
    row: list[tuple[str, str]] = []
    for c in _cap(categories, per_row=2):
        text = f"{c.get('emoji') or ''} {c['name']}".strip()
        row.append((text[:40], f"mod_price_cat:{c['category_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("⬅️  Назад", "mod_price_up")])
    return inline_kb(rows)


def kb_listing_edit_fields(listing_id: int) -> dict:
    """Что именно правим в поданном объявлении."""
    return inline_kb([
        [("📦 Название", f"editf:title:{listing_id}"), ("💰 Цена", f"editf:price:{listing_id}")],
        [("📝 Описание", f"editf:description:{listing_id}")],
        [("📞 Контакт", f"editf:contact_info:{listing_id}")],
        [("🌍 Города", f"editf_cities:{listing_id}")],
        [("⬅️  Назад", f"myedit:{listing_id}")],
    ])


def kb_edit_cities(channels: list[dict], selected: list[int], listing_id: int) -> dict:
    """Города при правке: отмечаем выбранные, «Сохранить» применяет набор."""
    chosen = {int(cid) for cid in selected}
    rows: list[list[tuple[str, str]]] = []
    for ch in _cap(channels):
        mark = "✅ " if int(ch["channel_id"]) in chosen else "▫️ "
        paused = " ⏸" if ch.get("is_paused") else ""
        rows.append([(f"{mark}{ch['city']}{paused}", f"editcity_toggle:{ch['channel_id']}")])
    rows.append([("💾 Сохранить", f"editcity_done:{listing_id}")])
    rows.append([("⬅️  Назад", f"editf_menu:{listing_id}")])
    return inline_kb(rows)


def kb_contact_input(back_payload: str = "back") -> dict:
    """Контакт для связи: можно написать текстом (в т.ч. чужой) или поделиться своим.

    «Поделиться контактом» — необязательная опция: продавец может размещать чужое
    объявление, поэтому основной способ — обычный текст (телефон или @username).
    """
    return {
        "type": "inline_keyboard",
        "payload": {"buttons": [
            [{"type": "request_contact", "text": "📱 Поделиться контактом"}],
            [{"type": "callback", "text": "⬅️  Назад", "payload": back_payload}],
        ]},
    }


def kb_skip_back(skip_payload: str = "skip", back_payload: str = "back") -> dict:
    return inline_kb([
        [("⏭ Пропустить", skip_payload), ("⬅️  Назад", back_payload)],
    ])


def kb_photos(back_payload: str = "back") -> dict:
    return inline_kb([
        [("⏭ Пропустить", "photos_skip"), ("✅ Готово", "photos_done")],
        [("⬅️  Назад", back_payload)],
    ])


def kb_price(back_payload: str = "back") -> dict:
    return inline_kb([
        [("🆓  Бесплатно", "price_free")],
        [("⬅️  Назад", back_payload)],
    ])


def kb_back() -> dict:
    return inline_kb([[("⬅️  Назад", "back")]])


def kb_dismiss(label: str = "✅  ОК", payload: str = "dismiss") -> dict:
    """Кнопка для сервисных сообщений: закрывает (удаляет) само сообщение.

    Такие сообщения не должны превращаться во второй «экран» — их закрывают,
    а живой экран (меню, панель, сценарий) остаётся один.
    """
    return inline_kb([[(label, payload)]])


def kb_admin_menu() -> dict:
    return inline_kb([
        [("📋 Модерация", "admin_mod"), ("📊  Статистика", "admin_stats")],
        [("📢  Каналы", "admin_channels"), ("🗂 Категории", "admin_cats")],
        [("👤  Модераторы", "admin_mods"), ("👥  Пользователи", "admin_users")],
        [("🚩 Жалобы", "admin_reports"), ("📜 Журнал действий", "admin_audit")],
        [("💰 Платежи", "admin_payments"), ("💸 Выплаты каналам", "admin_payouts")],
        [("⚙️  Настройки", "admin_settings")],
        [("⬅️  В главное меню", "start_menu")],
    ])

def kb_moderation(
    back_payload: str = "mod_menu",
    approve_payload: str = "mod_approve",
    reject_payload: str = "mod_reject",
) -> dict:
    """Клавиатура модерации. payload-ы и «В меню» разные у админа и у модератора канала."""
    return inline_kb([
        [("✅ Одобрить", approve_payload), ("❌ Отклонить", reject_payload)],
        [("⬅️  В меню", back_payload)],
    ])


def kb_moderator_menu(has_multiple_channels: bool = False, is_owner: bool = False) -> dict:
    rows: list = [
        [("📋 Модерация", "modq_open"), ("📊  Статистика", "mod_stats")],
        [("📢  Мой канал", "mod_channel"), ("⚙️  Настройки", "mod_settings")],
    ]
    if is_owner:
        rows.append([("👥 Модераторы канала", "mod_team")])
    if has_multiple_channels:
        rows.append([("🔀 Сменить канал", "mod_switch")])
    if WEBHOOK_URL:
        base = WEBHOOK_URL.rstrip("/")
        # Постоянный доступ к инструкциям: их не надо искать в переписке
        rows.append([{"type": "link", "text": "📘 Памятка модератора",
                      "url": f"{base}/moderator-guide"}])
        if is_owner:
            rows.append([{"type": "link", "text": "📘 Гайд для владельца",
                          "url": f"{base}/guide"}])
    rows.append([("⬅️  В главное меню", "start_menu")])
    return inline_kb(rows)


def kb_channel_moderators(moderators: list[dict]) -> dict:
    """Управление модераторами канала (доступно владельцу канала)."""
    rows: list[list[tuple[str, str]]] = [[("➕ Добавить модератора", "mod_team_add")]]
    for m in _cap(moderators):
        label = f"👤  {m['username'] or m['user_id']}"
        rows.append([(label[:60], f"mod_team_del:{m['user_id']}")])
    rows.append([("⬅️  В меню", "mod_menu")])
    return inline_kb(rows)


def kb_moderator_channels(channels: list[dict]) -> dict:
    """Выбор канала для модератора, который ведёт несколько каналов."""
    rows: list[list[tuple[str, str]]] = []
    for ch in _cap(channels):
        mark = "⏸ " if ch.get("is_paused") else ""
        rows.append([(f"{mark}{ch['city']} — {ch['title']}", f"mod_ch:{ch['channel_id']}")])
    rows.append([("⬅️  В меню", "mod_menu")])
    return inline_kb(rows)


def kb_moderator_channel(
    is_owner: bool = False, paid_sections: bool = False, is_paused: bool = False
) -> dict:
    """Карточка канала. Настройки канала — только владельцу, остальные только смотрят.

    Кнопка паузы — переключатель: если канал на паузе, она снимает паузу. Иначе
    снять паузу было бы нечем: владелец оставался заперт в состоянии «на паузе».
    """
    rows: list[list[tuple[str, str]]] = []
    if is_owner:
        pause_row = (
            ("▶️ Снять с паузы", "mod_channel_resume")
            if is_paused
            else ("⏸ Поставить на паузу", "mod_channel_pause")
        )
        rows.extend([
            [pause_row],
            [("✏️  Переименовать", "mod_channel_rename")],
            [("📜 Журнал канала", "mod_audit")],
        ])
        if paid_sections:
            rows.append([("💳 Платные разделы", "mod_prices")])
        rows.extend([
            [("🚪  Отказаться от сотрудничества", "mod_channel_leave")],
        ])
    rows.append([("⬅️  В меню", "mod_menu")])
    return inline_kb(rows)


def kb_confirm_leave() -> dict:
    return inline_kb([
        [("✅ Да, уверен", "mod_leave_confirm"), ("❌ Отмена", "mod_menu")],
    ])


def kb_listing_post(
    listing: dict, submit_link: str = "", similar_link: str = ""
) -> dict:
    """Клавиатура поста в канале.

    Обе кнопки ведут в мини-приложение: «Подать объявление» — на вкладку подачи,
    «Похожие объявления» — на вкладку каталога с подборкой по этому объявлению
    (`?startapp=...`). Ссылка работает всегда, колбэки из постов канала ведут себя
    ненадёжно, поэтому ссылка — основной вариант, колбэк — запасной.
    Телефоны печатаются в тексте: кнопкой-ссылкой звонок сделать нельзя
    (MAX принимает в `link` только http/https).
    """
    listing_id = listing["listing_id"]
    if similar_link:
        similar_button = {"type": "link", "text": "📌 Похожие объявления",
                          "url": similar_link}
    else:
        similar_button = {"type": "callback", "text": "📌 Похожие объявления",
                          "payload": f"similar:{listing_id}"}
    if submit_link:
        submit_button = {"type": "link", "text": "➕ Подать объявление",
                         "url": submit_link}
    else:
        submit_button = {"type": "callback", "text": "➕ Подать объявление",
                         "payload": "seller_start"}
    return {
        "type": "inline_keyboard",
        "payload": {"buttons": [[similar_button], [submit_button]]},
    }


def kb_categories_admin(categories: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = [[("➕ Добавить категорию", "admin_cat_add")]]
    row: list[tuple[str, str]] = []
    for c in _cap(categories, per_row=2):
        text = f"{c['emoji'] or ''} {c['name']}".strip()
        row.append((text, f"admin_cat_open:{c['category_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_category_card(
    category_id: int,
    subs: Optional[list[dict]] = None,
    level: int = 1,
    parent_id: Optional[int] = None,
    max_levels: int = MAX_CATEGORY_LEVELS,
) -> dict:
    """Карточка узла дерева категорий.

    Подкатегории этого уровня показываются кнопками — по ним можно спускаться
    дальше, поэтому видно, что внутри. «Добавить подкатегорию» скрывается,
    когда достигнута максимальная вложенность.
    """
    rows: list[list[tuple[str, str]]] = []
    for sub in _cap(list(subs or []), service_rows=4, per_row=1):
        text = f"📂  {sub['emoji'] or ''} {sub['name']}".strip()
        rows.append([(text, f"admin_cat_open:{sub['category_id']}")])
    if level < max_levels:
        rows.append([("➕ Добавить подкатегорию", f"admin_cat_sub:{category_id}")])
    rows.append([("✏️  Переименовать", f"admin_cat_ren:{category_id}")])
    rows.append([("🗑 Удалить", f"admin_cat_del:{category_id}")])
    back = f"admin_cat_open:{parent_id}" if parent_id else "admin_cats"
    rows.append([("⬅️  Назад", back)])
    return inline_kb(rows)


def kb_channels_admin(channels: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = [[("➕ Добавить канал", "admin_ch_add")]]
    for ch in _cap(channels):
        rows.append([(ch["title"], f"admin_ch_open:{ch['channel_id']}")])
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_channel_card(channel_id: int, is_paused: bool) -> dict:
    toggle = "▶️  Активировать" if is_paused else "⏸ На паузу"
    return inline_kb([
        [(toggle, f"admin_ch_toggle:{channel_id}")],
        [("✏️  Переименовать", f"admin_ch_ren:{channel_id}")],
        [("📝 Текст шапки", f"admin_ch_header:{channel_id}")],
        [("👑 Владелец канала", f"admin_ch_owner:{channel_id}")],
        [("🗑 Удалить", f"admin_ch_del:{channel_id}")],
        [("⬅️  Назад", "admin_channels")],
    ])


def _user_rows(users: list[dict], pick_prefix: str) -> list[list[tuple[str, str]]]:
    """Строки кнопок «выбери человека»: имя, а без ника — имя-заглушка с id.

    id показываем, когда ника нет: иначе двух «Без ника» невозможно различить.
    """
    rows: list[list[tuple[str, str]]] = []
    for u in _cap(users):
        name = str(u.get("username") or "").strip()
        label = f"👤 {name}" if name else f"👤 Без ника · {u['user_id']}"
        rows.append([(label[:60], f"{pick_prefix}:{u['user_id']}")])
    return rows


def kb_user_picker(
    users: list[dict], pick_prefix: str, manual_payload: str, back_payload: str
) -> dict:
    """Выбор человека из последних подключившихся — вводить user_id не нужно."""
    rows = _user_rows(users, pick_prefix)
    rows.append([("⌨️ Ввести вручную", manual_payload)])
    rows.append([("⬅️  Назад", back_payload)])
    return inline_kb(rows)


def kb_owner_picker(users: list[dict], channel_id: int, has_owner: bool) -> dict:
    """Выбор владельца канала из последних подключившихся (user_id вводить не нужно)."""
    rows: list[list[tuple[str, str]]] = _user_rows(
        users, f"admin_owner_pick:{channel_id}"
    )
    rows.append([("⌨️ Ввести вручную", f"admin_ch_owner_manual:{channel_id}")])
    if has_owner:
        rows.append([("🚫 Снять владельца", f"admin_owner_clear:{channel_id}")])
    rows.append([("⬅️  Назад", f"admin_ch_open:{channel_id}")])
    return inline_kb(rows)


def kb_stats() -> dict:
    return inline_kb([
        [("📅  За неделю", "stats_week"), ("📈  По категориям", "stats_cats")],
        [("📢  По каналам", "stats_channels")],
        [("⬅️  В меню", "admin_menu")],
    ])


def kb_catalog_listing(listing_id: int, report_link: str = "") -> dict:
    """Карточка в каталоге.

    «Похожие объявления» — действие: показывает другие объявления того же раздела и
    города, чтобы человек не уходил из каталога.
    «Пожаловаться» — ссылка в бота сразу на причины жалобы.
    """
    rows: list[list[dict]] = [
        [{"type": "callback", "text": "📌 Похожие объявления",
          "payload": f"similar:{listing_id}"}],
    ]
    if report_link:
        rows.append([{"type": "link", "text": "🚩 Пожаловаться", "url": report_link}])
    else:
        rows.append([{"type": "callback", "text": "🚩 Пожаловаться",
                      "payload": f"report:{listing_id}"}])
    rows.append([{"type": "callback", "text": "⬅️  Назад к списку", "payload": "back_to_list"}])
    return {"type": "inline_keyboard", "payload": {"buttons": rows}}


def kb_similar_listings(listings: list[dict], listing_id: int) -> dict:
    """Похожие объявления: по кнопке на объявление и возврат в карточку."""
    rows: list[list[tuple[str, str]]] = [
        [(f"{l['title'][:38]}", f"buyer_card:{l['listing_id']}")] for l in listings
    ]
    rows.append([("⬅️  Назад", f"buyer_card:{listing_id}")])
    return inline_kb(rows)


def kb_report_reasons(listing_id: int, reasons: dict) -> dict:
    """Причины жалобы: по кнопке на причину, чтобы не ждать ввода текста."""
    rows: list[list[tuple[str, str]]] = [
        [(label, f"reportr:{listing_id}:{code}")] for code, label in reasons.items()
    ]
    rows.append([("⬅️  Назад", f"buyer_card:{listing_id}")])
    return inline_kb(rows)


def kb_reports(reports: list[dict]) -> dict:
    """Список нерассмотренных жалоб для админа."""
    rows: list[list[tuple[str, str]]] = []
    for r in _cap(reports):
        title = r.get("listing_title") or "объявление"
        rows.append([(f"🚩 {title}"[:60], f"admin_rep:{r['report_id']}")])
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_report_card(listing_id: int, seller_id: int) -> dict:
    """Решения админа по жалобе."""
    return inline_kb([
        [("↩️ Вернуть объявление", f"admin_rep_restore:{listing_id}")],
        [("🗑 Удалить объявление", f"admin_rep_delete:{listing_id}")],
        [("🚫 Заблокировать продавца", f"admin_user_block:{seller_id}")],
        [("⬅️  К жалобам", "admin_reports")],
    ])


def kb_consent(pd_done: bool, offer_done: bool, base_url: str) -> dict:
    """Первый экран: два отдельных согласия и одна ссылка на документы.

    С 01.09.2025 согласие нельзя получать одним действием вместе с акцептом оферты
    (ч. 1 ст. 9 152-ФЗ), поэтому кнопки разные, а «Далее» работает только когда
    нажаты обе.

    Документы открываются одной кнопкой: три ссылки подряд визуально спорили с
    чекбоксами, и люди путали ссылку на документ с пунктом, который надо отметить.
    Дальше — страница `/legal` со списком всех документов.
    """
    base = (base_url or "").rstrip("/")
    rows: list[list] = []
    if base:
        # Не 📄: на телефоне он похож на пустой чекбокс, а ниже как раз чекбоксы
        rows.append([{"type": "link", "text": "📜 Ознакомиться с документами",
                      "url": f"{base}/legal"}])
    # Короткие подписи: MAX обрезает длинные («Согласие на обработку ПДн полу…»),
    # а человек должен видеть, что стоит галочка
    pd_label = "☑️ Согласие на ПДн" if pd_done else "⬜ Согласие на ПДн"
    offer_label = "☑️ Условия оферты" if offer_done else "⬜ Условия оферты"
    rows.append([(pd_label, "consent:pd")])
    rows.append([(offer_label, "consent:offer")])
    ready = pd_done and offer_done
    rows.append([("➡️ Далее" if ready else "➡️ Далее (нужны оба пункта)", "consent:done")])
    return inline_kb(rows)


def kb_user_card(
    user_id: int, is_blocked: bool, deleted: bool = False, has_consent: bool = False
) -> dict:
    action = (
        ("✅ Разблокировать", f"admin_user_unblock:{user_id}")
        if is_blocked
        else ("🚫 Заблокировать", f"admin_user_block:{user_id}")
    )
    rows: list[list[tuple[str, str]]] = [[action]]
    if has_consent:
        # Пригодится, когда документы обновились: человек проходит согласие заново
        rows.append([("↩️ Сбросить согласие", f"admin_user_reset_consent:{user_id}")])
    if not deleted:
        # Удаление персональных данных по требованию субъекта (152-ФЗ, ст. 17, 21)
        rows.append([("🗑 Удалить персональные данные", f"admin_user_forget:{user_id}")])
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_moderators_admin(mods: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = [[("➕ Добавить модератора", "admin_mod_add")]]
    for m in _cap(mods):
        label = f"👤  {m['username'] or m['user_id']} → {m['channel_title'] or m['channel_id']}"
        rows.append([(label[:60], f"admin_mod_open:{m['user_id']}:{m['channel_id']}")])
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_moderator_card(user_id: int, channel_id: int) -> dict:
    return inline_kb([
        [("🗑 Удалить модератора", f"admin_mod_del:{user_id}:{channel_id}")],
        [("⬅️  Назад", "admin_mods")],
    ])


def kb_settings(summary_on: bool = True) -> dict:
    """Настройки админа. Сводка — переключатель, а не «фиксированная» надпись."""
    summary_label = (
        "📊 Сводка раз в час: вкл" if summary_on else "📊 Сводка раз в час: выкл"
    )
    return inline_kb([
        [(summary_label, "admin_set_summary")],
        [("👁 Показать сводку сейчас", "admin_summary_now")],
        [("🔔 Тихий режим (сводка)", "admin_notify")],
        [("💾 Резервная копия сейчас", "admin_backup")],
        [("⬅️  В меню", "admin_menu")],
    ])


def kb_moderator_settings() -> dict:
    return inline_kb([
        [("🔔 Уведомления", "mod_notify")],
        [("⬅️  В меню", "mod_menu")],
    ])


def kb_mute_settings(prefix: str, back_payload: str, is_muted_now: bool = False) -> dict:
    """Тихий режим: 1 / 3 / 24 часа. prefix — mod_mute или admin_mute."""
    rows: list[list[tuple[str, str]]] = [
        [("🔕 На 1 час", f"{prefix}:1"), ("🔕 На 3 часа", f"{prefix}:3")],
        [("🔕 На 24 часа", f"{prefix}:24")],
    ]
    if is_muted_now:
        rows.append([("🔔 Включить уведомления", f"{prefix}:0")])
    rows.append([("⬅️  Назад", back_payload)])
    return inline_kb(rows)


def kb_moderation_reject_confirm() -> dict:
    return inline_kb([
        [("⬅️  Отмена", "mod_menu")],
    ])

def kb_main_menu(
    is_admin: bool = False, is_moderator: bool = False, channel_link: str = "",
    is_owner: bool = False,
) -> dict:
    """Главное меню. Кнопки панелей показываются только владельцу соответствующей роли.

    `is_owner` — человек владеет каналом: та же панель называется «панелью
    владельца», чтобы название не занижало его роль.

    `channel_link` — ссылка на канал, из которого человек пришёл по закреплённой шапке:
    тогда ниже «Мои объявления» появляется кнопка возврата в этот канал.
    """
    rows: list[list[tuple[str, str]]] = [
        [("📝  Подать объявление", "seller_start")],
        [("📂  Каталог", "buyer_start")],
        [("📋 Мои объявления", "my_listings")],
    ]
    if is_admin:
        rows.append([("👑  Админ-панель", "admin_open")])
    if is_moderator:
        label = "👑 Панель владельца" if is_owner else "🛡 Панель модератора"
        rows.append([(label, "mod_open")])
    kb = inline_kb(rows)
    if channel_link:
        # Возврат в канал — ссылка, поэтому добавляем отдельной строкой в конец
        kb["payload"]["buttons"].insert(
            3, [{"type": "link", "text": "⬅️  Вернуться в канал", "url": channel_link}]
        )
    return kb


def link_kb(rows: list[list[tuple[str, str]]]) -> dict:
    """Клавиатура из кнопок-ссылок: (текст, url).

    Нужна в каналах: нажатие сразу открывает нужный чат, а не присылает событие
    боту (в канале колбэк выглядит как «всплывающее сообщение» и путает людей).
    """
    buttons = [
        [{"type": "link", "text": text, "url": url} for text, url in row]
        for row in rows
    ]
    return {"type": "inline_keyboard", "payload": {"buttons": buttons}}


def kb_channel_header(bot_url: str = "", admin_url: str = "") -> dict:
    """Меню шапки канала: подать объявление и написать админу.

    Вторая кнопка ведёт в личный профиль владельца сервиса (MAX), а не в каталог:
    каталог человек и так видит в мини-приложении, а вопрос «куда написать» —
    самый частый. Адрес берётся из `config.ADMIN_CONTACT_URL`.
    """
    from config import ADMIN_CONTACT_URL

    admin_url = admin_url or ADMIN_CONTACT_URL
    if bot_url:
        return link_kb([
            [("📝  Подать объявление", bot_url)],
            [("✉️  Написать админу", admin_url)],
        ])
    # Ссылку на бота получить не удалось — оставляем колбэк, чтобы шапка не была пустой.
    # Второй кнопке колбэк не нужен: у неё всегда есть внешний адрес.
    return inline_kb([
        [("📝  Подать объявление", "seller_start")],
        [{"type": "link", "text": "✉️  Написать админу", "url": admin_url}],
    ])