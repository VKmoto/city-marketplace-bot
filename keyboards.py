"""Построители inline-клавиатур для MAX. Лимиты: 210 кнопок, 30 рядов, 7 в ряду."""

MAX_BUTTONS_PER_ROW = 7


def inline_kb(rows: list[list[tuple[str, str]]]) -> dict:
    """
    rows = [
        [("Текст кнопки", "callback_payload"), ...],
        ...
    ]
    Возвращает объект для поля attachments (inline_keyboard).
    """
    buttons = []
    for row in rows:
        buttons.append([
            {"type": "callback", "text": text, "payload": payload}
            for text, payload in row
        ])
    return {
        "type": "inline_keyboard",
        "payload": {"buttons": buttons},
    }


def kb_cities_toggle(cities: list[dict], selected_ids: list[int]) -> dict:
    """Клавиатура выбора городов с переключателями (для продавца)."""
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for ch in cities:
        mark = "✅" if ch["channel_id"] in selected_ids else "☐"
        row.append((f"{mark} {ch['city']}", f"sel_city:{ch['channel_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("➡️  Далее", "cities_done"), ("⬅️  Отмена", "cancel")])
    return inline_kb(rows)


def kb_categories(categories: list[dict], prefix: str = "cat") -> dict:
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for c in categories:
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
    for c in categories:
        text = f"{c['emoji'] or ''} {c['name']}".strip()
        row.append((text, f"buyer_cat:{c['category_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("🔍 Поиск по словам", "buyer_search"), ("⬅️  Сменить город", "buyer_change_city")])
    return inline_kb(rows)


def kb_cities_for_buyer(cities: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for ch in cities:
        row.append((ch["city"], f"buyer_city:{ch['channel_id']}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("🔍 Поиск по словам", "buyer_search")])
    return inline_kb(rows)


def kb_listing_preview() -> dict:
    return inline_kb([
        [("✅ Опубликовать", "listing_publish")],
        [("✏️  Изменить", "listing_edit"), ("❌ Отмена", "listing_cancel")],
    ])


def kb_listing_manage(listing_id: int) -> dict:
    return inline_kb([
        [("✏️  Редактировать", f"myedit:{listing_id}"), ("🗑 Удалить", f"mydel:{listing_id}")],
        [("✅ Продано", f"mysold:{listing_id}")],
        [("⬅️  К списку", "my_listings")],
    ])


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


def kb_admin_menu() -> dict:
    return inline_kb([
        [("📋 Модерация", "admin_mod"), ("📊  Статистика", "admin_stats")],
        [("📢  Каналы", "admin_channels"), ("🗂 Категории", "admin_cats")],
        [("👤  Модераторы", "admin_mods"), ("⚙️  Настройки", "admin_settings")],
    ])

def kb_moderation() -> dict:
    return inline_kb([
        [("✅ Одобрить", "mod_approve"), ("❌ Отклонить", "mod_reject")],
        [("⬅️  В меню", "mod_menu")],
    ])


def kb_moderator_menu() -> dict:
    return inline_kb([
        [("📋 Модерация", "modq_open"), ("📊  Статистика", "mod_stats")],
        [("📢  Мой канал", "mod_channel"), ("⚙️  Настройки", "mod_settings")],
    ])


def kb_moderator_channel() -> dict:
    return inline_kb([
        [("⏸ Поставить на паузу", "mod_channel_pause")],
        [("✏️  Переименовать", "mod_channel_rename")],
        [("🚪  Отказаться от сотрудничества", "mod_channel_leave")],
        [("⬅️  В меню", "mod_menu")],
    ])


def kb_confirm_leave() -> dict:
    return inline_kb([
        [("✅ Да, уверен", "mod_leave_confirm"), ("❌ Отмена", "mod_menu")],
    ])


def kb_categories_admin(categories: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = [[("➕ Добавить категорию", "admin_cat_add")]]
    row: list[tuple[str, str]] = []
    for c in categories:
        text = f"{c['emoji'] or ''} {c['name']}".strip()
        row.append((text, f"admin_cat_open:{c['category_id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_category_card(category_id: int) -> dict:
    return inline_kb([
        [("➕ Добавить подкатегорию", f"admin_cat_sub:{category_id}")],
        [("✏️  Переименовать", f"admin_cat_ren:{category_id}")],
        [("🗑 Удалить", f"admin_cat_del:{category_id}")],
        [("⬅️  Назад", "admin_cats")],
    ])


def kb_channels_admin(channels: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = [[("➕ Добавить канал", "admin_ch_add")]]
    for ch in channels:
        rows.append([(ch["title"], f"admin_ch_open:{ch['channel_id']}")])
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_channel_card(channel_id: int, is_paused: bool) -> dict:
    toggle = "▶️  Активировать" if is_paused else "⏸ На паузу"
    return inline_kb([
        [(toggle, f"admin_ch_toggle:{channel_id}")],
        [("✏️  Переименовать", f"admin_ch_ren:{channel_id}")],
        [("🗑 Удалить", f"admin_ch_del:{channel_id}")],
        [("⬅️  Назад", "admin_channels")],
    ])


def kb_stats() -> dict:
    return inline_kb([
        [("📅  За неделю", "stats_week"), ("📈  По категориям", "stats_cats")],
        [("📢  По каналам", "stats_channels")],
        [("⬅️  В меню", "admin_menu")],
    ])


def kb_catalog_listing(listing_id: int) -> dict:
    return inline_kb([
        [("💬  Связаться с продавцом", f"contact:{listing_id}")],
        [("⬅️  Назад к списку", "back_to_list")],
    ])


def kb_pagination(page: int, total: int, prefix: str = "page") -> dict:
    rows: list[list[tuple[str, str]]] = []
    nav: list[tuple[str, str]] = []
    if page > 0:
        nav.append(("⬅️  Назад", f"{prefix}:{page - 1}"))
    if (page + 1) * 5 < total:
        nav.append(("Вперёд ➡️ ", f"{prefix}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("⬅️  К подкатегориям", "buyer_back_sub"), ("🔍 Поиск", "buyer_search")])
    return inline_kb(rows)

def kb_moderators_admin(mods: list[dict]) -> dict:
    rows: list[list[tuple[str, str]]] = [[("➕ Добавить модератора", "admin_mod_add")]]
    for m in mods:
        label = f"👤  {m['username'] or m['user_id']} → {m['channel_title'] or m['channel_id']}"
        rows.append([(label[:60], f"admin_mod_open:{m['user_id']}:{m['channel_id']}")])
    rows.append([("⬅️  В меню", "admin_menu")])
    return inline_kb(rows)


def kb_moderator_card(user_id: int, channel_id: int) -> dict:
    return inline_kb([
        [("🗑 Удалить модератора", f"admin_mod_del:{user_id}:{channel_id}")],
        [("⬅️  Назад", "admin_mods")],
    ])


def kb_settings() -> dict:
    return inline_kb([
        [("📊  Отчёт раз в час", "admin_set_summary")],
        [("⬅️  В меню", "admin_menu")],
    ])


def kb_moderator_settings() -> dict:
    return inline_kb([
        [("⬅️  В меню", "mod_menu")],
    ])


def kb_moderation_reject_confirm() -> dict:
    return inline_kb([
        [("⬅️  Отмена", "mod_menu")],
    ])

def kb_main_menu() -> dict:
    return inline_kb([
        [("📝  Подать объявление", "seller_start")],
        [("📂  Каталог", "buyer_start")],
        [("📋 Мои объявления", "my_listings")],
    ])


def kb_channel_header() -> dict:
    """Меню для публикации в канале (закреп)."""
    return inline_kb([
        [("📝  Подать объявление", "seller_start"), ("📂  Каталог", "buyer_start")],
    ])