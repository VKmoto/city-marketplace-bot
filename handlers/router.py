"""Диспетчер апдейтов. Без текстовых команд — только кнопки."""
import logging
from importlib import import_module

from config import ADMIN_USER_ID
from utils import db_guard, fsm
from utils.fsm import S
from models import upsert_user

logger = logging.getLogger("bot.router")

CALLBACK_ROUTES = [
    # Общие
    ("start_menu", "menu"),
    ("dismiss", "menu"),
    # Первый экран: согласие на ПДн и оферта. Без этой строки нажатия на «⬜ Согласен…»
    # уходили в «неизвестный payload», и бот не пускал дальше — блокирующий баг входа
    ("consent:", "menu"),
    ("seller_start", "seller"),
    ("my_listings", "seller"),
    # Покупатель (до seller: иначе back_to_list попадает в seller)
    ("buyer_", "buyer"),
    ("back_to_list", "buyer"),
    ("contact:", "buyer"),
    ("similar:", "buyer"),
    ("report", "buyer"),
    ("page:", "buyer"),
    # Продавец
    ("sel_city:", "seller"),
    ("cities_done", "seller"),
    ("cancel", "seller"),
    ("seller_cat:", "seller"),
    ("seller_subcat:", "seller"),
    ("price_free", "seller"),
    ("skip", "seller"),
    ("photos_skip", "seller"),
    ("photos_done", "seller"),
    ("listing_publish", "seller"),
    ("listing_edit", "seller"),
    ("listing_cancel", "seller"),
    ("editf", "seller"),
    ("promo", "seller"),
    ("pay:", "seller"),
    ("myedit:", "seller"),
    ("mydel:", "seller"),
    ("mysold:", "seller"),
    # Админ/модератор
    ("admin_", "admin"),
    ("mod_", "moderator"),
    ("modq_", "moderator"),
    ("stats_", "admin"),
]

# Модули, которые могут «владеть» экраном — по ним кнопка back выбирает обработчик.
KNOWN_MODULES = {"menu", "seller", "buyer", "moderator", "admin"}


def module_by_state(state: str) -> str:
    """Резервный выбор модуля для back, если экран ещё не запомнен."""
    if state.startswith("admin_") or state == "admin_moderating":
        return "admin"
    if state.startswith("mod_") or state == "mod_moderating":
        return "moderator"
    if state.startswith("buyer_"):
        return "buyer"
    if state.startswith("seller_"):
        return "seller"
    # Ни состояния, ни метки экрана: безопаснее показать главное меню,
    # чем уйти в seller и не ответить пользователю вовсе.
    return "menu"


def _safe_upsert_user(user_id: int, user_obj: dict) -> None:
    try:
        name = user_obj.get("name") or user_obj.get("username") or user_obj.get("first_name")
        upsert_user(user_id, name)
    except Exception:
        logger.exception("upsert_user failed for %s", user_id)


async def handle_callback(callback: dict, api) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    # База недоступна — не навигируем вообще. Иначе человек «телепортируется»:
    # проверка согласия не читает данные и показывает первый экран, кнопки
    # не срабатывают, и выглядит это как поломка логики, а не авария хостера.
    if not db_guard.db_ready():
        await db_guard.notify_unavailable(api, user_id, ADMIN_USER_ID)
        return

    _safe_upsert_user(user_id, user)

    # Без согласия на обработку ПДн и принятия оферты в бот не пускаем
    if payload != "dismiss" and not payload.startswith("consent:"):
        from handlers import menu as consent_menu

        if not consent_menu.has_consent(user_id):
            _, _, live = fsm.get_state(user_id)
            await consent_menu.show_consent_gate(user_id, api, live)
            return

    # Любое действие убирает ранее присланные сервисные сообщения (сводки,
    # уведомления): они «эфемерные» и не должны копиться в чате
    if payload != "dismiss":
        try:
            from handlers import menu
            await menu.cleanup_service_messages(api, user_id)
        except Exception:
            logger.exception("Не удалось убрать сервисные сообщения")

    state, data, _ = fsm.get_state(user_id)

    # Универсальная кнопка "back" — возвращаем в тот модуль, который нарисовал
    # текущий экран. Состояния FSM для этого мало: у экранов админки (журнал,
    # статистика, жалобы, платежи) состояние остаётся idle, и back уходил в seller,
    # где для idle ничего не делал — кнопка «не работала».
    if payload == "back":
        module_name = str(data.get("screen") or "")
        if module_name not in KNOWN_MODULES:
            module_name = module_by_state(state)
        try:
            module = import_module(f"handlers.{module_name}")
            await module.on_callback(callback, api)
        except Exception:
            logger.exception("Ошибка в %s.on_callback (back)", module_name)
        return

    # Роутинг
    handler_name = None
    for prefix, name in CALLBACK_ROUTES:
        if payload == prefix or payload.startswith(prefix):
            handler_name = name
            break

    if handler_name is None:
        logger.debug("Неизвестный callback payload: %s", payload)
        return

    # Запоминаем, чей экран сейчас перед пользователем: по этой метке кнопка
    # "back" вернёт его в нужный модуль, даже если состояние FSM осталось idle.
    try:
        fsm.update_data(user_id, screen=handler_name)
    except Exception:
        logger.exception("Не удалось запомнить экран пользователя %s", user_id)

    try:
        module = import_module(f"handlers.{handler_name}")
        await module.on_callback(callback, api)
    except Exception:
        logger.exception("Ошибка в %s.on_callback (payload=%s)", handler_name, payload)


async def handle_message(message: dict, api) -> None:
    """Текст или медиа от пользователя: эфемерные сообщения чистим и здесь."""
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return

    # База недоступна — отвечаем одной плашкой, сценарии не запускаем
    if not db_guard.db_ready():
        await db_guard.notify_unavailable(api, user_id, ADMIN_USER_ID)
        return

    try:
        from handlers import menu
        await menu.cleanup_service_messages(api, user_id)
    except Exception:
        logger.exception("Не удалось убрать сервисные сообщения")

    _safe_upsert_user(user_id, sender)

    # Любое сообщение до согласия: показываем первый экран, сценарии не запускаем
    from handlers import menu as consent_menu

    if not consent_menu.has_consent(user_id):
        _, _, live = fsm.get_state(user_id)
        await consent_menu.show_consent_gate(user_id, api, live)
        return

    state, _, _ = fsm.get_state(user_id)

    # FSM продавца
    if state in (
        S.SELLER_TITLE, S.SELLER_PRICE, S.SELLER_DESCRIPTION,
        S.SELLER_CONTACT, S.SELLER_PHOTOS,
    ):
        try:
            from handlers import seller
            await seller.on_message(message, api)
        except Exception:
            logger.exception("Ошибка в seller.on_message")
        return

    # FSM правки уже поданного объявления
    if state in (
        S.SELLER_EDIT_TITLE, S.SELLER_EDIT_PRICE,
        S.SELLER_EDIT_DESCRIPTION, S.SELLER_EDIT_CONTACT,
    ):
        try:
            from handlers import seller
            await seller.on_edit_message(message, api)
        except Exception:
            logger.exception("Ошибка в seller.on_edit_message")
        return

    # FSM покупателя
    if state == S.BUYER_SEARCH:
        try:
            from handlers import buyer
            await buyer.on_message(message, api)
        except Exception:
            logger.exception("Ошибка в buyer.on_message")
        return

    # FSM админа/модератора
    if state.startswith("admin_") or state.startswith("mod_"):
        try:
            if state.startswith("admin_"):
                from handlers import admin
                await admin.on_message(message, api)
            else:
                from handlers import moderator
                await moderator.on_message(message, api)
        except Exception:
            logger.exception("Ошибка в admin/moderator on_message")
        return

    body = message.get("body") or {}
    text = (body.get("text") or "").strip()

    # Команда «покажи меню» работает из любого состояния.
    try:
        from handlers import menu
        if menu.is_menu_command(text):
            await menu.on_text(user_id, api, text, state)
            return
    except Exception:
        logger.exception("Ошибка в обработке команды меню")

    # Текст вне сценария: показываем меню, чтобы было чем продолжить. Без этого
    # после очистки чата или перезапуска бота пользователь оставался без кнопок.
    try:
        from handlers import menu
        if await menu.on_text(user_id, api, text, state):
            return
    except Exception:
        logger.exception("Ошибка в menu.on_text")

    logger.debug("Текст вне FSM от %s", user_id)