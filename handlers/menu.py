"""Главное меню в личке: приветствие, возврат в меню и текст вне сценария.

Меню показывается тремя путями, чтобы после очистки чата или перезапуска бота
пользователь не оставался без кнопок:

- событие «Начать» (`bot_started`) — приветствие;
- команда в чате: `/start`, `start`, `меню`, `начать`, `старт`;
- любое сообщение вне сценария (FSM в состоянии idle) — «не понял, вот меню».
"""
import logging
import re
from typing import Optional

from config import ADMIN_USER_ID, LEGAL_VERSION, WEBHOOK_URL
from max_api import MaxAPI
from models import (
    clear_user_consent,
    get_channel,
    get_user_consents,
    has_full_consent,
    is_admin,
    set_user_consent,
    user_is_channel_owner,
    user_is_moderator,
)
from keyboards import kb_consent, kb_main_menu
from utils import fsm
from utils.common import extract_message_id, render, replace_screen, send_new
from utils.fsm import S

logger = logging.getLogger("bot.menu")

GREETING = "👋  Привет! Я бот городской барахолки.\nВыбери, что хочешь сделать:"
MENU_PROMPT = "Выбери раздел:"
# Команды, которые всегда возвращают в меню и сбрасывают текущий сценарий
MENU_COMMANDS = {"start", "menu", "меню", "начать", "старт", "привет", "hi", "hello"}

CONSENT_TEXT = (
    "👋 Привет! Это бот городской барахолки в MAX.\n\n"
    "Чтобы им пользоваться, нужно два отдельных подтверждения:\n"
    "1) согласие на обработку персональных данных;\n"
    "2) принятие условий договора-оферты.\n\n"
    "Документы открываются по кнопкам ниже. Без согласия на обработку данных бот "
    "не сможет показать ваши объявления покупателям и передать им контакт для связи."
)


CONSENT_OUTDATED_NOTE = (
    "⚠️ Документы обновились (редакция {version}). Подтвердите согласие и условия "
    "оферты заново — старые отметки относятся к прежней редакции и не действуют.\n"
    "Доступ к боту вернётся сразу после подтверждения.\n\n"
)


def legal_base_url() -> str:
    """Базовый адрес страниц с документами (тот же домен, что и вебхук)."""
    return (WEBHOOK_URL or "").rstrip("/")


def consent_state(user_id: int) -> tuple[bool, bool, bool]:
    """(согласие на ПДн, оферта, отметки устарели) — с учётом редакции документов.

    Галочка в первом экране показывает **действующее** согласие, а не факт нажатия
    когда-то: после смены редакции старые отметки не действуют, и человек должен
    видеть пустые квадраты, а не «всё уже отмечено, но дальше не пускает».
    """
    try:
        consents = get_user_consents(user_id) or {}
    except Exception:
        logger.exception("Не удалось прочитать согласия пользователя %s", user_id)
        consents = {}
    version_ok = str(consents.get("consent_version") or "") >= LEGAL_VERSION
    pd_done = bool(consents.get("consent_pd_at")) and version_ok
    offer_done = bool(consents.get("consent_offer_at")) and version_ok
    has_any = bool(consents.get("consent_pd_at")) or bool(consents.get("consent_offer_at"))
    outdated = has_any and not version_ok
    return pd_done, offer_done, outdated


async def show_consent_gate(
    user_id: int,
    api: MaxAPI,
    msg_id: Optional[str] = None,
    pd_done: Optional[bool] = None,
    offer_done: Optional[bool] = None,
    outdated: Optional[bool] = None,
) -> None:
    """Первый экран бота: согласие на ПДн и принятие оферты — разными действиями.

    `pd_done`/`offer_done` можно передать готовыми: после нажатия состояние известно,
    и лишний запрос в БД только замедляет отклик кнопки.
    """
    if pd_done is None or offer_done is None or outdated is None:
        pd_done, offer_done, outdated = consent_state(user_id)
    text = CONSENT_TEXT
    if outdated:
        text = CONSENT_OUTDATED_NOTE.format(version=LEGAL_VERSION.replace("-", ".")) + text
    await render(
        user_id, api, msg_id, text,
        kb_consent(pd_done, offer_done, legal_base_url()),
    )


def has_consent(user_id: int) -> bool:
    """Пускаем в бот только после обоих действий.

    Если состояние не удалось прочитать (сбой БД), считаем, что согласия нет:
    пустить в бот без подтверждения нельзя, это уже юридический риск, а не удобство.
    Человек увидит первый экран и сможет нажать ещё раз.
    """
    try:
        return has_full_consent(user_id, LEGAL_VERSION)
    except Exception:
        logger.exception("Не удалось проверить согласие пользователя %s", user_id)
        return False


async def on_consent_callback(user_id: int, api: MaxAPI, msg_id: Optional[str], payload: str) -> None:
    """Обрабатывает нажатия первого экрана: согласие, оферта, «Далее».

    Галочки работают как переключатели: повторное нажатие снимает отметку (это отзыв
    согласия — он должен быть так же доступен, как согласие).
    """
    from utils import notify

    action = payload.split(":", 1)[-1]
    pd_done, offer_done, outdated = consent_state(user_id)

    def _save(kind: str, value: bool) -> bool:
        """Пишет отметку и говорит человеку, если база не приняла.

        Молчащий сбой выглядит как «галочка не ставится» — лучше явное сообщение.
        """
        try:
            if value:
                set_user_consent(user_id, kind, LEGAL_VERSION)
            else:
                clear_user_consent(user_id, kind)
            return True
        except Exception:
            logger.exception("Не удалось сохранить согласие %s (%s)", user_id, kind)
            return False

    if action == "pd":
        if pd_done:
            if not _save("pd", False):
                await notify.send_warning(
                    api, user_id,
                    "⚠️ Не удалось снять отметку: база не ответила. Попробуйте ещё раз.",
                )
                return
            logger.info("Согласие на обработку ПДн отозвано: %s", user_id)
            pd_done = False
        else:
            if not _save("pd", True):
                await notify.send_warning(
                    api, user_id,
                    "⚠️ Не удалось сохранить согласие: база не ответила. "
                    "Попробуйте нажать ещё раз.",
                )
                return
            logger.info("Согласие на обработку ПДн получено: %s (%s)", user_id, LEGAL_VERSION)
            pd_done = True
            if outdated:
                # Редакция одна на обе отметки: чтобы не получилось «согласие новое,
                # а оферта от прежней редакции», вторую отметку просим заново
                _save("offer", False)
                offer_done = False
                outdated = True
            else:
                outdated = False
        await show_consent_gate(
            user_id, api, msg_id, pd_done=pd_done, offer_done=offer_done, outdated=outdated
        )
        return

    if action == "offer":
        if offer_done:
            if not _save("offer", False):
                await notify.send_warning(
                    api, user_id,
                    "⚠️ Не удалось снять отметку: база не ответила. Попробуйте ещё раз.",
                )
                return
            logger.info("Принятие оферты отозвано: %s", user_id)
            offer_done = False
        else:
            if not _save("offer", True):
                await notify.send_warning(
                    api, user_id,
                    "⚠️ Не удалось сохранить отметку об оферте: база не ответила. "
                    "Попробуйте нажать ещё раз.",
                )
                return
            logger.info("Оферта принята: %s (%s)", user_id, LEGAL_VERSION)
            offer_done = True
            if outdated:
                # См. ветку «pd»: вторая отметка должна быть от той же редакции
                _save("pd", False)
                pd_done = False
            else:
                outdated = False
        await show_consent_gate(
            user_id, api, msg_id, pd_done=pd_done, offer_done=offer_done,
            outdated=outdated,
        )
        return

    if action == "done":
        if not (pd_done and offer_done):
            await notify.send_warning(
                api, user_id,
                "Нужны оба подтверждения: согласие на обработку данных и принятие оферты.",
            )
            await show_consent_gate(
                user_id, api, msg_id, pd_done=pd_done, offer_done=offer_done,
                outdated=outdated,
            )
            return
        await send_main_menu(user_id, api, GREETING, reset=True)


def _roles(user_id: int) -> tuple[bool, bool, bool]:
    """Возвращает (админ, модератор, владелец канала) для главного меню.

    Владелец — это тоже модератор (доступ к панели тот же), но кнопка называется
    «панель владельца»: он не наёмный модератор, а хозяин канала.
    """
    try:
        return (
            bool(is_admin(user_id) or user_id == ADMIN_USER_ID),
            bool(user_is_moderator(user_id)),
            bool(user_is_channel_owner(user_id)),
        )
    except Exception:
        logger.exception("Не удалось определить роли пользователя %s", user_id)
        return user_id == ADMIN_USER_ID, False, False


def _menu_keyboard(user_id: int) -> dict:
    is_adm, is_mod, is_owner = _roles(user_id)
    return kb_main_menu(
        is_admin=is_adm,
        is_moderator=is_mod,
        channel_link=_return_channel_link(user_id),
        is_owner=is_owner and is_mod,
    )


def _return_channel_link(user_id: int) -> str:
    """Ссылка на канал, откуда человек пришёл по шапке (для кнопки «Вернуться»).

    Ссылку канала отдаёт `GET /chats/{chatId}` (поле `link`); сохраняем её при
    добавлении канала. Если человек пришёл не из канала или ссылки нет — кнопки нет.
    """
    try:
        _, data, _ = fsm.get_state(user_id)
        chat_id = data.get("from_channel_id")
        if not chat_id:
            return ""
        channel = get_channel(int(chat_id))
        return str((channel or {}).get("link") or "")
    except Exception:
        logger.exception("Не удалось получить ссылку канала для %s", user_id)
        return ""


def main_menu_keyboard(user_id: int) -> dict:
    """Главное меню пользователя — для экранов, которые его заменяют."""
    return _menu_keyboard(user_id)


async def notify_and_render(
    user_id: int,
    api: MaxAPI,
    msg_id,
    warning: str,
    text: str,
    keyboard: Optional[dict] = None,
) -> None:
    """Плашка-предупреждение отдельным сообщением + экран с действиями.

    Единый образец для «информации без действий»: сообщение уходит вниз, без кнопок,
    и исчезает при следующем нажатии; кнопки остаются в действии (меню, панель,
    список), а не приклеиваются к тексту предупреждения.
    """
    from utils import notify

    await notify.send_warning(api, user_id, warning)
    await render(user_id, api, msg_id, text, keyboard)


async def show_warning_with_menu(
    user_id: int,
    api: MaxAPI,
    msg_id,
    warning: str,
    title: str = "Выбери раздел:",
) -> None:
    """Предупреждение отдельной плашкой, действие — главное меню."""
    await notify_and_render(user_id, api, msg_id, warning, title, _menu_keyboard(user_id))


def is_menu_command(text: str) -> bool:
    """Текст — команда «покажи меню» (например, /start или «меню»)?"""
    return (text or "").strip().lower().lstrip("/") in MENU_COMMANDS


async def send_main_menu(
    user_id: int, api: MaxAPI, text: str = MENU_PROMPT, reset: bool = False
) -> None:
    """Присылает главное меню, заменяя прежний экран.

    Раньше меню всегда уходило новым сообщением, поэтому после каждого перезапуска
    в чате копились одинаковые меню. Теперь прежний экран удаляется (его mid берётся
    из FSM или из базы — она переживает перезапуск), а новое меню занимает его место.

    Это единственная точка входа в меню, поэтому проверка согласия стоит здесь: иначе
    в бот можно было попасть в обход первого экрана — так и случилось со стартовым
    меню администратора, которое приходило без согласия и заменяло окно документов.
    """
    if not has_consent(user_id):
        await replace_screen(
            user_id, api, CONSENT_TEXT, kb_consent(False, False, legal_base_url()),
            reset=True,
        )
        return
    await replace_screen(user_id, api, text, _menu_keyboard(user_id), reset=reset)


async def on_bot_started(update: dict, api: MaxAPI) -> None:
    """Пользователь нажал «Начать» в профиле бота.

    «Начать» = показать меню заново. Старый экран удаляем и присылаем новый: после
    очистки переписки прежнее сообщение в чате отсутствует, но `PUT /messages`
    всё равно отвечает успехом — и пользователь не увидел бы ничего.

    Если пришли по ссылке-кнопке «Пожаловаться» (start=report_<id>), сразу открываем
    причины жалобы на это объявление.
    """
    user = update.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    payload = str(update.get("payload") or update.get("start_payload") or "")
    channel_id = _channel_from_payload(payload)
    if channel_id:
        fsm.update_data(user_id, from_channel_id=channel_id)

    # Первый вход: пока документы и просим два отдельных подтверждения.
    # Ссылки из канала (report/similar) тоже ждут согласия — иначе мы обрабатывали бы
    # данные человека, который ещё ничего не подтвердил.
    if not has_consent(user_id):
        await replace_screen(user_id, api, CONSENT_TEXT,
                             kb_consent(False, False, legal_base_url()), reset=True)
        if channel_id:
            fsm.update_data(user_id, from_channel_id=channel_id)
        return

    target = _start_payload_target(payload)
    if target:
        kind, listing_id = target
        await replace_screen(user_id, api, "Загружаю…", None, reset=True)
        from handlers import buyer as buyer_handler

        live_msg_id = fsm.get_state(user_id)[2]
        if kind == "report":
            await buyer_handler._render_report_reasons(user_id, api, live_msg_id, listing_id)
        else:
            await buyer_handler._render_similar(user_id, api, live_msg_id, listing_id)
        if channel_id:
            fsm.update_data(user_id, from_channel_id=channel_id)
        return

    # Клавиатуру собираем до сброса состояния (в ней нужна ссылка на канал),
    # а сам канал запоминаем заново уже после clear()
    keyboard = _menu_keyboard(user_id)
    await replace_screen(user_id, api, GREETING, keyboard, reset=True)
    if channel_id:
        fsm.update_data(user_id, from_channel_id=channel_id)


def _channel_from_payload(payload: str) -> Optional[int]:
    """ch_-1001234567890 → -1001234567890 (переход из шапки канала)."""
    if not payload.startswith("ch_"):
        return None
    raw = payload[3:].strip()
    return int(raw) if re.fullmatch(r"-?\d+", raw) else None


def _start_payload_target(payload: str):
    """report_123 / similar_123 → ('report'|'similar', 123). Иначе None."""
    for prefix, kind in (("report_", "report"), ("similar_", "similar")):
        if payload.startswith(prefix):
            raw = payload[len(prefix):].strip()
            return (kind, int(raw)) if raw.isdigit() else None
    return None


def _report_listing_from_payload(payload: str) -> Optional[int]:
    """Оставлено для совместимости: report_123 → 123."""
    target = _start_payload_target(payload)
    return target[1] if target and target[0] == "report" else None

async def on_text(user_id: int, api: MaxAPI, text: str, state: str) -> bool:
    """Текст вне сценария: показываем меню, чтобы было чем продолжить.

    Возвращает True, если ответили пользователю.
    """
    if is_menu_command(text):
        await send_main_menu(user_id, api, "🔄  Начнём заново.\n\n" + MENU_PROMPT, reset=True)
        return True
    if state == S.IDLE:
        await send_main_menu(user_id, api, "Не понял сообщение — вот меню.\n\n" + MENU_PROMPT)
        return True
    return False


async def cleanup_service_messages(api: MaxAPI, user_id: int) -> None:
    """Удаляет ранее присланные сервисные сообщения.

    Вызывается при любом действии пользователя: сводки и уведомления «живут» до
    следующего нажатия кнопки, поэтому чат не зарастает старыми сводками.
    Живой экран не трогаем никогда: иначе можно остаться с пустым чатом.
    """
    _, _, live = fsm.get_state(user_id)
    for mid in fsm.pop_service_msgs(user_id):
        if live and str(live) == str(mid):
            logger.warning("Сервисное сообщение совпало с живым экраном %s — не удаляю", mid)
            continue
        try:
            await api.delete_message(mid)
        except Exception:
            logger.warning("Не удалось удалить сервисное сообщение %s", mid)


async def _dismiss(callback: dict, api: MaxAPI, user_id: int) -> None:
    """Закрывает сервисное сообщение: удаляет его и не трогает живой экран."""
    message = callback.get("message") or {}
    mid = extract_message_id({"message": message})
    _, _, live = fsm.get_state(user_id)
    ids = fsm.pop_service_msgs(user_id)
    if mid and str(mid) not in ids:
        ids.append(str(mid))
    for item in ids:
        if live and str(live) == str(item):
            # Это не служебная плашка, а текущий экран — удалять нельзя
            logger.warning("Попытка закрыть живой экран %s — пропускаю", item)
            continue
        try:
            deleted = await api.delete_message(item)
        except Exception:
            deleted = False
            logger.exception("Не удалось удалить сервисное сообщение %s", item)
        if not deleted and str(item) == str(mid):
            # Удалить не получилось — хотя бы убираем кнопки
            await api.update_message(item, "✅ Закрыто.")


async def on_callback(callback: dict, api: MaxAPI) -> None:
    payload = callback.get("payload") or ""
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    if not user_id:
        return

    if payload.startswith("consent:"):
        _, _, msg_id = fsm.get_state(user_id)
        await on_consent_callback(user_id, api, msg_id, payload)
        return

    if payload == "dismiss":
        await _dismiss(callback, api, user_id)
        return

    # Без обоих подтверждений в бот не пускаем: показываем первый экран
    if not has_consent(user_id):
        _, _, msg_id = fsm.get_state(user_id)
        await show_consent_gate(user_id, api, msg_id)
        return

    if payload in ("start_menu", "back"):
        _, _, msg_id = fsm.get_state(user_id)
        if payload == "start_menu":
            # Возврат в меню сбрасывает незавершённый сценарий
            fsm.clear(user_id)
        await render(user_id, api, msg_id, "Выбери раздел:", _menu_keyboard(user_id))
