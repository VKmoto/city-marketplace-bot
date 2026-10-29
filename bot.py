"""
Точка входа. aiohttp-сервер + вебхук от MAX + фоновые задачи.

Все обращения к PostgreSQL и Redis синхронные (psycopg2, redis-py), поэтому
апдейты обрабатываются в пуле потоков (utils/worker.py): главный event loop
отвечает MAX сразу и не блокируется запросами к БД.
"""
import asyncio
import faulthandler
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from aiohttp import web

from config import (
    APP_VERSION,
    BOT_TOKEN,
    WEBHOOK_URL,
    WEBHOOK_SECRET,
    PORT,
    ADMIN_USER_ID,
    ADMIN_HOURLY_SUMMARY,
    LISTING_AUTODELETE_DAYS,
    LISTING_EXPIRY_WARNING_DAYS,
    PAYMENT_PROVIDER,
    PAYMENT_RETURN_URL,
    BACKUP_ENABLED,
    BACKUP_HOUR,
    LISTINGS_RETENTION_DAYS,
    PAYMENTS_RETENTION_DAYS,
    MONTHLY_REPORT_ENABLED,
    MONTHLY_REPORT_HOUR,
)
from database import init_db
from middlewares.webhook_secret import verify_webhook_request
from middlewares.rate_limiter import is_rate_limited
from max_api import MaxAPI
from utils import fsm
from utils import miniapp
from utils import notify
from utils.tls import check_max_api_tls
from utils.worker import UpdateWorkers
from utils import timefmt
from utils.db_backup import seconds_until

logger = logging.getLogger("bot")

RATE_LIMIT_REQUESTS = 30
RATE_LIMIT_WINDOW = 30
WEBHOOK_CHECK_SECONDS = 15 * 60
QUIET_SUMMARY_INTERVAL = 24 * 60 * 60
DAY_SECONDS = 24 * 60 * 60
HOUR_SECONDS = 60 * 60


async def handle_webhook(request: web.Request) -> web.Response:
    if not verify_webhook_request(request):
        return web.Response(status=401, text="unauthorized")
    try:
        update = await request.json()
    except Exception:
        return web.Response(status=400, text="bad json")

    # Отвечаем MAX сразу (он ждёт 200 не дольше 30 секунд), а разбор апдейта
    # ставим в очередь потоков-воркеров.
    #
    # `POST /answers` здесь не вызываем: MAX требует в теле либо обновлённое
    # сообщение, либо всплывающее уведомление (`message` or `notification` required),
    # а нам нужно только отпустить кнопку. Свой экран бот всё равно присылает
    # отдельным `PUT /messages`, поэтому подтверждение заменяло бы одно поведение
    # другим и давало 400 на каждое нажатие.
    request.app["workers"].submit(process_update, update)
    return web.Response(status=200, text="ok")


async def handle_root_post(request: web.Request) -> web.Response:
    """В корень домена что-то постучалось — обычно это платёжные уведомления.

    Так выглядит ошибка настройки: в кабинете указан домен без `/payments/<провайдер>`.
    `/` отвечает «bot is alive», сервис считает уведомление доставленным, а платёж
    остаётся неподтверждённым. Молчать об этом нельзя — пишем предупреждение.
    """
    logger.warning(
        "POST на корень домена %s: похоже, адрес уведомлений платёжного сервиса указан "
        "без /payments/yookassa", request.path
    )
    return web.Response(
        status=404,
        text="Денежные уведомления принимаются на /payments/yookassa, а не на корень.",
        content_type="text/plain",
    )


async def handle_payment_notification(request: web.Request) -> web.Response:
    """HTTP-уведомление платёжного провайдера (ЮMoney / ЮKassa).

    Подпись проверяем сразу (это быстро и без БД), а работу с базой отдаём воркеру,
    чтобы синхронные запросы не блокировали сервер.
    """
    from utils import payments

    provider = request.match_info.get("provider", "")
    data: dict = {}
    try:
        data = dict(await request.post())
    except Exception:
        logger.debug("Уведомление %s пришло не формой", provider)
    if not data:
        try:
            payload = await request.json()
            data = dict(payload) if isinstance(payload, dict) else {}
        except Exception:
            data = {}

    if payments.is_modern_yookassa_notification(data):
        # Уведомления актуального API ЮKassa не подписаны: подлинность подтверждаем
        # повторным запросом платежа (так рекомендует документация), это делает воркер.
        request.app["workers"].submit(process_payment_notification, provider, data)
        return web.Response(text="OK")

    if not payments.check_notification(provider, data):
        logger.warning("Отклонено уведомление от %s: подпись не совпала", provider)
        return web.Response(status=403, text="bad signature")

    request.app["workers"].submit(process_payment_notification, provider, data)
    return web.Response(text="OK")


async def handle_legal_doc(request: web.Request) -> web.Response:
    """Отдаёт юридические документы: /legal/privacy, /legal/consent, /legal/offer.

    Документы обязаны быть в свободном доступе (ч. 2 ст. 18.1 152-ФЗ), а в MAX ссылки
    в кнопках бывают только http(s) — поэтому они живут на этом же домене.
    """
    name = request.match_info.get("doc") or "index"
    allowed = {"index", "privacy", "consent", "offer"}
    if name not in allowed:
        raise web.HTTPNotFound()
    path = Path(__file__).parent / "legal" / f"{name}.html"
    try:
        html = await asyncio.to_thread(path.read_text, encoding="utf-8")
    except FileNotFoundError:
        logger.error("Юридический документ не найден: %s", path)
        raise web.HTTPNotFound()
    return web.Response(text=html, content_type="text/html", charset="utf-8")


async def handle_shared_static(request: web.Request) -> web.Response:
    """Статика для документов и гайдов (пока только общий стиль).

    Один stylesheet на все страницы: юридические тексты и гайды выглядят так же,
    как мини-приложение. Белый список имён — чтобы маршрут не отдавал что попало.
    """
    name = request.match_info.get("file", "")
    if name not in {"docs.css"}:
        raise web.HTTPNotFound()
    path = Path(__file__).parent / "static" / name
    try:
        body = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError:
        raise web.HTTPNotFound()
    return web.Response(body=body, content_type="text/css", charset="utf-8",
                        headers={"Cache-Control": "no-cache"})


async def handle_guide(request: web.Request) -> web.Response:
    """Гайд для владельцев каналов (/guide) и памятка для модераторов
    (/moderator-guide).

    Живут на сервере, потому что их нужно просто отправить ссылкой — без docx
    и вложений.
    """
    path_info = str(getattr(request, "path", "") or "").rstrip("/")
    name = "moderator-guide" if path_info.endswith("moderator-guide") else "guide"
    files = {"guide": "guide.html", "moderator-guide": "moderator-guide.html"}
    filename = files[name]
    path = Path(__file__).parent / "static" / filename
    try:
        html = await asyncio.to_thread(path.read_text, encoding="utf-8")
    except FileNotFoundError:
        logger.error("Инструкция не найдена: %s", path)
        raise web.HTTPNotFound()
    return web.Response(text=html, content_type="text/html", charset="utf-8")


async def handle_pay_result(request: web.Request) -> web.Response:
    """Куда ЮKassa возвращает человека после оплаты: /pay/success и /pay/fail.

    После успешной оплаты ведём обратно в **мини-приложение**, а не в чат: услуга
    покупается из «Моих объявлений», и человек ждёт увидеть её там же — выделенную
    карточку. Ссылка на бота остаётся запасным путём: мини-приложение может быть
    недоступно, а бот открывается всегда.

    В ссылке приходит номер платежа и подпись (`p` и `t`): по ним страница
    предлагает оставить почту для чека и не даёт подставить чужой платёж.
    """
    ok = request.match_info.get("result") == "success"
    from utils.common import mini_app_link
    from utils.pay_page import render_pay_page

    bot_link = ""
    app_link = ""
    try:
        api = request.app.get("max_api")
        username = await api.get_username() if api else ""
        if username:
            bot_link = f"https://max.ru/{username}"
            app_link = mini_app_link(username, "mine")
    except Exception:
        logger.exception("Не удалось получить username бота для страницы оплаты")

    payment_id = 0
    token = ""
    email = ""
    try:
        from utils import payments

        raw_id = request.query.get("p") or ""
        token = request.query.get("t") or ""
        if raw_id and payments.check_pay_return_token(raw_id, token):
            payment_id = int(raw_id)
    except Exception:
        logger.exception("Не удалось проверить подпись платежа на странице оплаты")
        payment_id, token = 0, ""

    if payment_id:
        # Почта — необязательное украшение страницы: сбой базы не должен её ронять
        try:
            from models import get_payment

            email = str((get_payment(payment_id) or {}).get("email") or "")
        except Exception:
            logger.exception("Не удалось прочитать почту заявки #%s", payment_id)

    html = render_pay_page(
        ok=ok, app_link=app_link, bot_link=bot_link,
        payment_id=payment_id, payment_token=token, email=email,
    )
    return web.Response(text=html, content_type="text/html")


async def handle_pay_email(request: web.Request) -> web.Response:
    """Почта для чека со страницы успешной оплаты.

    Поле необязательное: платёж уже прошёл, и человек ничего не должен. Но чек НПД
    формируется в «Мой налог» вручную, и без адреса его некуда отправить — поэтому
    спрашиваем и складываем в заявку (`payments.email`). Подпись из ссылки не даёт
    поставить почту на чужой платёж.
    """
    from utils import payments
    from utils.pay_page import render_bad_link, render_email_saved, render_pay_page
    from utils.validation import valid_email

    try:
        form = await request.post()
    except Exception:
        form = {}

    raw_id = str(form.get("p") or "")
    token = str(form.get("t") or "")

    app_link = ""
    bot_link = ""
    try:
        api = request.app.get("max_api")
        username = await api.get_username() if api else ""
        if username:
            bot_link = f"https://max.ru/{username}"
            from utils.common import mini_app_link

            app_link = mini_app_link(username, "mine")
    except Exception:
        logger.exception("Не удалось получить username бота для страницы почты")

    if not payments.check_pay_return_token(raw_id, token):
        logger.warning("Страница оплаты: неверная подпись платежа %r", raw_id)
        html = render_bad_link(app_link=app_link, bot_link=bot_link)
        return web.Response(text=html, content_type="text/html", status=400)

    payment_id = int(raw_id)
    email, error = valid_email(form.get("email"))
    if error:
        html = render_pay_page(
            ok=True, app_link=app_link, bot_link=bot_link,
            payment_id=payment_id, payment_token=token,
            email=str(form.get("email") or ""), email_error=error,
        )
        return web.Response(text=html, content_type="text/html", status=400)

    from models import set_payment_email

    saved = set_payment_email(payment_id, email)
    if not saved:
        logger.warning("Страница оплаты: заявка #%s не найдена", payment_id)
        html = render_bad_link(app_link=app_link, bot_link=bot_link)
        return web.Response(text=html, content_type="text/html", status=404)

    logger.info("Почта для чека сохранена: заявка #%s, %s", payment_id, email)
    html = render_email_saved(email=email, app_link=app_link, bot_link=bot_link)
    return web.Response(text=html, content_type="text/html")


async def process_payment_notification(api: MaxAPI, provider: str, data: dict) -> None:
    """Выполняется в потоке-воркере: подтверждает оплату и включает продвижение."""
    from utils import payments
    from models import (
        get_payment,
        get_payment_by_external_id,
    )

    payment = None
    expected_amount = None

    if payments.is_modern_yookassa_notification(data):
        parsed = payments.parse_yookassa_notification(data)
        event = parsed.get("event")
        if event == "payment.canceled":
            await _process_cancelled_payment(api, parsed, get_payment, get_payment_by_external_id)
            return
        if event != "payment.succeeded":
            logger.info("Уведомление ЮKassa %s не подтверждает оплату", event)
            return
        # перепроверяем платёж в API, а не доверяем телу уведомления
        confirmed = await payments.fetch_yookassa_payment(parsed.get("external_id"))
        if not confirmed or confirmed.get("status") != "succeeded":
            logger.warning(
                "ЮKassa не подтвердила платёж %s — продвижение не включаем",
                parsed.get("external_id"),
            )
            return
        if parsed.get("payment_id"):
            payment = get_payment(int(parsed["payment_id"]))
        if payment is None:
            payment = get_payment_by_external_id(parsed.get("external_id"))
        expected_amount = (confirmed.get("amount") or {}).get("value")
    else:
        if not payments.should_activate(provider, data):
            # предварительная проверка заказа (checkOrder в старом протоколе ЮKassa)
            logger.info("Уведомление %s не подтверждает оплату — пропускаю", provider)
            return
        external_id = payments.extract_external_id(provider, data)
        payment = get_payment_by_external_id(external_id) if external_id else None
        expected_amount = payments.extract_amount(provider, data)

    if not payment:
        logger.warning("Платёж по уведомлению %s не найден", provider)
        return

    if expected_amount is not None:
        try:
            if float(payment["amount"]) != float(str(expected_amount).replace(",", ".")):
                logger.error(
                    "Сумма в уведомлении (%s) не совпала с заявкой #%s (%s)",
                    expected_amount, payment["payment_id"], payment["amount"],
                )
                return
        except (TypeError, ValueError):
            logger.warning("Не удалось сравнить суммы для заявки #%s", payment["payment_id"])

    from utils.billing import activate_paid_payment

    if await activate_paid_payment(api, payment):
        logger.info("Оплата подтверждена (%s), заявка #%s", provider, payment["payment_id"])

async def _process_cancelled_payment(api: MaxAPI, parsed: dict, get_payment, get_by_external) -> None:
    """`payment.canceled`: деньги не пришли — закрываем заявку и говорим продавцу.

    Без этой ветки заявка оставалась «pending» навсегда: продавец видел «ждёт оплаты»,
    а объявление из платного раздела так и не публиковалось и не возвращалось в очередь.
    """
    from utils import payments
    from utils.billing import apply_failed_payment

    payment = None
    if parsed.get("payment_id"):
        try:
            payment = get_payment(int(parsed["payment_id"]))
        except (TypeError, ValueError):
            payment = None
    if payment is None and parsed.get("external_id"):
        payment = get_by_external(parsed["external_id"])
    if not payment:
        logger.warning(
            "Отмена оплаты ЮKassa: заявка не найдена (payment_id=%s, id=%s)",
            parsed.get("payment_id"), parsed.get("external_id"),
        )
        return

    # Тело уведомления не подписано: подлинность подтверждаем запросом в API,
    # иначе отмену любого чужого платежа можно изобразить обычным POST-ом.
    confirmed = await payments.fetch_yookassa_payment(parsed.get("external_id"))
    if not confirmed or confirmed.get("status") != "canceled":
        logger.warning(
            "Отмена оплаты не подтверждена ЮKassa (заявка #%s, статус %s) — пропускаю",
            payment["payment_id"], (confirmed or {}).get("status"),
        )
        return

    text = await apply_failed_payment(api, payment)
    logger.info("Оплата отменена (ЮKassa), заявка #%s", payment["payment_id"])
    try:
        await notify.send_warning(api, payment["user_id"], text)
    except Exception:
        logger.exception("Не удалось уведомить продавца об отмене оплаты")


def _extract_user_id(update: dict):
    for path in (
        ("callback", "user", "user_id"),
        ("message", "sender", "user_id"),
        ("user", "user_id"),  # bot_started
    ):
        node = update
        try:
            for key in path:
                node = node[key]
            return int(node)
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _update_kind(update: dict) -> str:
    """Тип апдейта — для логов и для решения, ограничивать ли его."""
    kind = str(update.get("update_type") or "")
    if kind:
        return kind
    if "callback" in update:
        return "message_callback"
    if "message" in update:
        return "message_created"
    if "bot_started" in update:
        return "bot_started"
    return "other"


async def process_update(api: MaxAPI, update: dict) -> None:
    """Выполняется в потоке-воркере: синхронные БД и Redis здесь не блокируют сервер."""
    user_id = _extract_user_id(update)
    kind = _update_kind(update)
    # «Начать» не ограничиваем: пользователь может нажать несколько раз подряд, а
    # меню обязано появиться. Лимит защищает от флуда кнопок и текста, не от старта.
    if user_id and kind != "bot_started" and is_rate_limited(
        user_id, "update",
        max_requests=RATE_LIMIT_REQUESTS, window_seconds=RATE_LIMIT_WINDOW,
    ):
        logger.warning("Rate limit для user_id=%s (%s)", user_id, kind)
        return
    await dispatch_update(update, api)


def _update_type(update: dict) -> str:
    """Тип апдейта MAX.

    Основной источник — поле `update_type` (MAX присылает
    `{"update_type": "bot_started", "timestamp": ..., "user": {...}}`).
    Проверка по ключам оставлена для совместимости с ручными тестами.
    """
    kind = str(update.get("update_type") or "")
    if kind:
        return kind
    if "callback" in update:
        return "message_callback"
    if "message" in update:
        return "message_created"
    if "bot_started" in update:
        return "bot_started"
    return ""


async def _on_bot_added(update: dict, api: MaxAPI) -> None:
    """Бота добавили в чат или канал: сразу предлагаем админу завести город.

    Так админу не нужно узнавать chat_id в сторонних ботах: MAX присылает его
    в самом событии (поле chat_id), остаётся только ввести название города.
    """
    chat_id = update.get("chat_id")
    if not chat_id:
        return
    title = ""
    try:
        info = await api.get_chat(int(chat_id))
        title = str(info.get("title") or "")
        # Ссылка канала: по ней кнопка «Вернуться в канал» вернёт человека в канал.
        # У приватного канала это ссылка-приглашение, а is_public = False.
        from models import set_channel_link

        set_channel_link(
            int(chat_id),
            str(info.get("link") or ""),
            bool(info["is_public"]) if "is_public" in info else None,
        )
    except Exception:
        logger.exception("Не удалось получить данные чата %s", chat_id)
    is_channel = bool(update.get("is_channel"))
    logger.info(
        "Бот добавлен в %s %s (%s)", "канал" if is_channel else "чат", chat_id, title or "без названия"
    )
    if not ADMIN_USER_ID:
        return
    from handlers import admin as admin_handler

    await admin_handler.offer_new_channel(api, int(chat_id), title, is_channel=is_channel)


async def _on_chat_title_changed(update: dict, api: MaxAPI) -> None:
    """Пользователь переименовал канал — держим название в базе актуальным."""
    chat_id = update.get("chat_id")
    title = update.get("title") or (update.get("chat") or {}).get("title")
    if not chat_id or not title:
        return
    from models import get_channel, update_channel_title

    if get_channel(int(chat_id)):
        update_channel_title(int(chat_id), str(title))
        logger.info("Название канала %s обновлено: %s", chat_id, title)


async def _on_bot_removed(update: dict, api: MaxAPI) -> None:
    """Бота удалили из канала — город больше не обслуживается."""
    chat_id = update.get("chat_id")
    if not chat_id:
        return
    from models import deactivate_channel, get_channel

    if get_channel(int(chat_id)):
        deactivate_channel(int(chat_id))
        logger.warning("Бот удалён из канала %s — канал деактивирован", chat_id)


async def _on_dialog_cleared(update: dict, api: MaxAPI) -> None:
    """Пользователь очистил переписку: забываем экран, чтобы следующий ушёл новым.

    Раньше после очистки чата бот правил невидимое сообщение (PUT отвечал успехом),
    и казалось, что он не отвечает.
    """
    user_id = _extract_user_id(update) or update.get("chat_id")
    if not user_id:
        return
    fsm.clear(int(user_id))
    logger.info("Диалог очищен, состояние экрана сброшено: %s", user_id)


async def dispatch_update(update: dict, api: MaxAPI) -> None:
    kind = _update_type(update)
    try:
        if "callback" in update or kind == "message_callback":
            from handlers import router
            await router.handle_callback(update.get("callback") or {}, api)
        elif "message" in update or kind == "message_created":
            from handlers import router
            await router.handle_message(update.get("message") or {}, api)
        elif "bot_started" in update or kind == "bot_started":
            # Нажатие «Начать»: раньше эта ветка не срабатывала, потому что ключа
            # bot_started в апдейте нет — есть только update_type
            from handlers import menu
            await menu.on_bot_started(update, api)
        elif kind == "bot_added":
            await _on_bot_added(update, api)
        elif kind == "chat_title_changed":
            await _on_chat_title_changed(update, api)
        elif kind == "bot_removed":
            await _on_bot_removed(update, api)
        elif kind == "dialog_cleared":
            await _on_dialog_cleared(update, api)
        elif kind in ("bot_stopped", "dialog_removed"):
            logger.info("Пользователь остановил бота: %s", _extract_user_id(update))
        else:
            logger.info("Апдейт без обработчика: type=%r, ключи=%s", kind, list(update.keys()))
    except Exception:
        logger.exception("Ошибка обработки апдейта")


async def on_startup(app: web.Application) -> None:
    try:
        await _startup_steps(app)
    except Exception:
        # Без этого падение старта уходило в stderr, которого в панели Amvera
        # может не быть: снаружи это выглядело как «приложение не запускается,
        # в логах пусто». Теперь причина видна там же, где остальные логи.
        logger.exception("СТАРТ НЕ УДАЛСЯ — приложение не поднимется")
        raise


async def _startup_steps(app: web.Application) -> None:
    logger.info("Старт приложения, версия %s...", APP_VERSION)
    init_db()
    # Видно сразу: Redis или резервное хранение в памяти (бот работает и без Redis)
    logger.info("Хранилище состояний и счётчиков: %s", fsm.storage_status())
    # Ключи попыток мини-приложения: Redis, а если он недоступен — наша база.
    # Проверка тут же и решает, куда писать до перезапуска.
    logger.info("Ключи попыток мини-приложения: %s", miniapp.storage_status())
    api = MaxAPI(BOT_TOKEN)
    app["max_api"] = api

    if ADMIN_USER_ID:
        _grant_admin_role(ADMIN_USER_ID)

    workers = UpdateWorkers(lambda: MaxAPI(BOT_TOKEN))
    workers.start()
    app["workers"] = workers

    # Самопроверка TLS: в логе сразу видно, проходит ли проверка сертификата MAX
    tls_ok, tls_detail = await asyncio.to_thread(check_max_api_tls)
    (logger.info if tls_ok else logger.error)("Проверка TLS до MAX Bot API: %s", tls_detail)

    await _log_payment_setup()

    webhook_full = f"{WEBHOOK_URL.rstrip('/')}/webhook"
    # Пересоздаём подписку: старая могла остаться с прежним секретом (MAX присылает
    # апдейты с чужим заголовком, мы отвечаем 403 — и бот молчит без ошибок)
    await _reset_webhook(api, webhook_full)

    _start_background_tasks()
    # Тяжёлые сетевые шаги — в фоне. Пока они шли в on_startup, порт не открывался:
    # healthcheck Amvera в это время видел мёртвый сервис и мог перезапустить
    # контейнер — снаружи это выглядело как «приложение не запускается, в логах пусто».
    app["post_startup"] = asyncio.create_task(_post_startup(api))
    logger.info("Старт завершён, сервер открывает порт %s", PORT)


async def _post_startup(api: MaxAPI) -> None:
    """Догоняющие задачи после открытия порта: ссылки в шапках, платные посты, плашка."""
    for title, step in (
        ("ссылки в закрепах каналов", _backfill_channel_links),
        ("посты платных объявлений", _refresh_promoted_posts),
        ("плашка админу о старте", _notify_admin_on_start),
    ):
        try:
            await step(api)
        except Exception:
            logger.exception("После старта не удалось обновить: %s", title)


async def _refresh_promoted_posts(api: MaxAPI) -> None:
    """Перерисовывает посты платных объявлений при старте.

    Оформление «ПОДНЯТО» (ярлык, крупный заголовок, цена-ценник) живёт только в
    посте канала. После изменения разметки уже опубликованные посты остались бы
    прежними до следующей правки объявления, поэтому обновляем их на старте.
    Список маленький — только активные продвижения, и правка идемпотентна.
    """
    from handlers.seller import _sync_channel_posts
    from models import get_promoted_listing_ids

    try:
        listing_ids = await asyncio.to_thread(get_promoted_listing_ids)
    except Exception:
        logger.exception("Не удалось получить список платных объявлений")
        return
    updated = 0
    for listing_id in listing_ids:
        try:
            updated += await _sync_channel_posts(api, listing_id)
        except Exception:
            logger.exception("Не удалось перерисовать пост платного объявления %s", listing_id)
    if listing_ids:
        logger.info("Платные посты перерисованы: объявлений %s, постов %s",
                    len(listing_ids), updated)


async def _log_payment_setup() -> None:
    """Пишет на старте, настроены ли платежи и куда придут уведомления.

    Без этой строки подключение ЮKassa — угадывание: непонятно, приняла ли ЮKassa
    ключи, тестовый магазин или боевой, и на какой адрес настроены уведомления.
    Самая частая ошибка — указать в кабинете корень домена: он отвечает «bot is alive»
    и оплата никогда не подтверждается.
    """
    from utils import payments

    if PAYMENT_PROVIDER not in ("yookassa", "yoomoney"):
        if payments.yookassa_configured():
            logger.warning(
                "Реквизиты ЮKassa заданы, но PAYMENT_PROVIDER не указан — считаю ЮKassa. "
                "Добавьте PAYMENT_PROVIDER=yookassa в переменные проекта."
            )
        else:
            logger.info(
                "Онлайн-оплата не настроена: заявки на продвижение и размещение "
                "подтверждает админ вручную"
            )
        return

    if PAYMENT_PROVIDER == "yoomoney":
        logger.info("Платёжный провайдер: ЮMoney (уведомления на /payments/yoomoney)")
        return

    if not payments.yookassa_configured():
        logger.warning(
            "PAYMENT_PROVIDER=yookassa, но YOOKASSA_SHOP_ID/YOOKASSA_SECRET_KEY не заданы — "
            "работает ручное подтверждение оплаты"
        )
        return

    account = await payments.fetch_yookassa_account()
    if account:
        logger.info("ЮKassa: %s", payments.describe_yookassa_account(account))
    else:
        logger.warning("ЮKassa: реквизиты заданы, но /v3/me не ответила — проверьте ключи")
    logger.info(
        "HTTP-уведомления ЮKassa должны быть настроены на %s "
        "(не на корень домена — иначе платежи не подтверждаются)",
        payments.yookassa_notification_url(),
    )
    logger.info("После оплаты человек вернётся на %s", PAYMENT_RETURN_URL)
    if not PAYMENT_RETURN_URL.startswith("https://"):
        # ЮKassa отклоняет платёж с неподходящим return_url, а сообщение в
        # мини-приложении общее — без этой строки причину не найти
        logger.warning(
            "PAYMENT_RETURN_URL не начинается с https:// — ЮKassa может отклонить "
            "создание платежа: %r", PAYMENT_RETURN_URL,
        )


async def _backfill_channel_links(api: MaxAPI) -> None:
    """Обновляет ссылки каналов и кнопки шапки на «назад в канал».

    Ссылку спрашиваем **каждый раз**, а не только когда её нет: у приватного
    канала это ссылка-приглашение, и владелец может перевыпустить её — тогда
    сохранённая ссылка перестаёт работать и кнопка «Вернуться в канал» ведёт
    в никуда. Заодно узнаём и запоминаем тип канала (публичный/приватный).
    """
    from keyboards import kb_channel_header
    from models import (
        channel_header_text,
        get_all_channels_for_admin,
        set_channel_header_mid,
        set_channel_link,
        update_channel_title,
    )
    from utils.common import bot_deep_link, extract_message_id

    try:
        bot_username = await api.get_username()
    except Exception:
        logger.exception("Не удалось получить username бота для шапок каналов")
        bot_username = ""

    for ch in get_all_channels_for_admin():
        channel_id = ch["channel_id"]
        try:
            info = await api.get_chat(channel_id) or {}
            set_channel_link(
                channel_id,
                str(info.get("link") or ""),
                bool(info["is_public"]) if "is_public" in info else None,
            )
            # Название канала в MAX могло измениться, пока бот был выключен:
            # держим его актуальным (в интерфейсе показывается системное имя `city`)
            max_title = str(info.get("title") or "").strip()
            if max_title and max_title != (ch.get("title") or ""):
                update_channel_title(channel_id, max_title)
                logger.info("Название канала %s в MAX обновлено: %s", channel_id, max_title)

            start_url = bot_deep_link(bot_username, f"ch_{channel_id}")
            if not start_url:
                continue
            # Шапку ищем по сохранённому mid: свой текст мог быть любым, и по первым
            # словам её уже не узнать. Старые строки без mid — по стандартному началу.
            header_mid = str(ch.get("header_mid") or "")
            pinned = await api.get_pinned_message(channel_id)
            message = (pinned or {}).get("message") or {}
            body = message.get("body") or {}
            mid = header_mid or str(body.get("mid") or "")
            is_ours = bool(header_mid) or str(body.get("text") or "").startswith(
                "Добро пожаловать"
            )
            if not mid or not is_ours:
                continue
            await api.update_message(
                mid,
                channel_header_text(ch),
                attachments=[kb_channel_header(start_url)],
            )
            if not header_mid:
                set_channel_header_mid(channel_id, mid)
            logger.info("Шапка канала %s обновлена: кнопки ведут с возвратом", channel_id)
        except Exception:
            logger.exception("Не удалось обновить шапку канала %s", channel_id)


async def _notify_admin_on_start(api: MaxAPI) -> None:
    """Присылает админу главное меню при старте, заменяя прежнее.

    Меню нужно всегда: после очистки чата у админа не остаётся ни приглашения, ни
    кнопок. Дублей больше нет — прежний экран удаляется (его mid восстанавливается
    из базы, поэтому переживает перезапуск).

    Админ — такой же субъект персональных данных: если он ещё не подтвердил согласие
    и оферту, вместо меню придёт первый экран (`send_main_menu` проверяет это сам).
    """
    if not ADMIN_USER_ID:
        return
    try:
        from handlers import menu

        await menu.send_main_menu(
            ADMIN_USER_ID, api,
            f"♻️  Бот перезапущен (версия {APP_VERSION}).\n\n{menu.MENU_PROMPT}",
            reset=True,
        )
    except Exception:
        logger.exception("Не удалось отправить меню администратору при старте")


def _grant_admin_role(user_id: int) -> None:
    """Проставляет роль admin, чтобы is_admin() работал не только по ADMIN_USER_ID."""
    from models import upsert_user, set_user_role

    try:
        upsert_user(user_id)
        set_user_role(user_id, "admin")
    except Exception:
        logger.exception("Не удалось выдать роль admin пользователю %s", user_id)


async def on_shutdown(app: web.Application) -> None:
    workers = app.get("workers")
    if workers:
        workers.stop()
    api = app.get("max_api")
    if api:
        await api.close()


# ==================== Фоновые задачи ====================

def _start_background_tasks() -> None:
    """Фоновые задачи идут в отдельных потоках: их запросы к БД не блокируют сервер.

    Первый прогон — сразу после старта, иначе на Amvera с частыми рестартами
    задача не выполнится ни разу.
    """
    threading.Thread(target=_maintenance_thread, name="maintenance", daemon=True).start()
    # Закрепы платных объявлений: срок короткий (от 3 дней), поэтому проверяем
    # чаще, чем раз в сутки — иначе объявление висело бы в шапке лишние часы
    threading.Thread(target=_pins_thread, name="channel-pins", daemon=True).start()
    if ADMIN_USER_ID and ADMIN_HOURLY_SUMMARY:
        threading.Thread(target=_summary_thread, name="hourly-summary", daemon=True).start()
    if ADMIN_USER_ID and BACKUP_ENABLED:
        threading.Thread(target=_backup_thread, name="daily-backup", daemon=True).start()
    if ADMIN_USER_ID and MONTHLY_REPORT_ENABLED:
        threading.Thread(
            target=_monthly_report_thread, name="monthly-report", daemon=True
        ).start()
    threading.Thread(target=_webhook_thread, name="webhook-watchdog", daemon=True).start()


def _backup_thread() -> None:
    asyncio.run(_daily_backup_loop())


def _pins_thread() -> None:
    asyncio.run(_pins_loop())


PIN_CHECK_SECONDS = 300


async def _pins_loop() -> None:
    """Раз в 5 минут снимает истёкшие платные закрепы и возвращает шапку канала.

    Срок закрепа — от 3 дней, а место в шапке одно: если проверять раз в сутки,
    объявление провисит лишние часы, а человек уже оплатил другой срок.
    """
    from utils.billing import release_expired_pins

    api = MaxAPI(BOT_TOKEN)
    try:
        while True:
            try:
                released = await release_expired_pins(api)
                if released:
                    logger.info("Закрепы: снято истёкших %s", released)
            except Exception:
                logger.exception("Ошибка проверки закрепов каналов")
            await asyncio.sleep(PIN_CHECK_SECONDS)
    finally:
        await api.close()


def _monthly_report_thread() -> None:
    asyncio.run(_monthly_report_loop())


async def _monthly_report_loop() -> None:
    """Первое число каждого месяца в MONTHLY_REPORT_HOUR отправляет сводку за прошлый месяц."""
    while True:
        wait = seconds_until(MONTHLY_REPORT_HOUR, 0, day=1)
        logger.info(
            "Сводка за месяц: следующий запуск через %.1f ч (1-е число, %02d:00 %s)",
            wait / 3600, MONTHLY_REPORT_HOUR, timefmt.tz_label(),
        )
        await asyncio.sleep(wait)
        api = MaxAPI(BOT_TOKEN)
        try:
            await _send_monthly_report(api)
        except Exception:
            logger.exception("Не удалось отправить сводку за месяц")
        finally:
            await api.close()


async def _send_monthly_report(api: MaxAPI) -> bool:
    """Собирает и отправляет админу сводку по платежам за прошлый месяц."""
    from utils import monthly_report, notify

    if not ADMIN_USER_ID:
        logger.warning("Сводка за месяц пропущена: не задан ADMIN_USER_ID")
        return False
    try:
        stats = await asyncio.to_thread(monthly_report.collect_month_stats)
    except Exception:
        logger.exception("Не удалось собрать сводку за месяц")
        return False
    text = monthly_report.monthly_report_text(stats)
    try:
        await api.send_message(user_id=ADMIN_USER_ID, text=text)
        logger.info(
            "Сводка за %s отправлена: поступлений %s ₽, платежей %s",
            stats["start"].strftime("%m.%Y"), stats["total"], stats["count"],
        )
        return True
    except Exception:
        logger.exception("Не удалось отправить сводку за месяц")
        return False


async def _daily_backup_loop() -> None:
    """Раз в сутки в 02:00 по местному времени отправляет бэкап базы админу в MAX.

    Время считается от текущего момента к ближайшим 02:00 — так перезапуск контейнера
    не сдвигает расписание и не приводит к двум бэкапам за ночь.
    """
    while True:
        wait = seconds_until(BACKUP_HOUR, 0)
        logger.info(
            "Резервная копия: следующий запуск через %.1f ч (%02d:00 %s)",
            wait / 3600, BACKUP_HOUR, timefmt.tz_label(),
        )
        try:
            await asyncio.sleep(wait)
            await _send_backup(MaxAPI(BOT_TOKEN))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Не удалось сделать резервную копию — попробую через сутки")
            await asyncio.sleep(3600)


async def _send_backup(api: MaxAPI) -> bool:
    """Собирает снимок базы и отправляет его файлом админу."""
    from utils import db_backup

    if not ADMIN_USER_ID:
        logger.warning("Резервная копия пропущена: не задан ADMIN_USER_ID")
        return False
    try:
        filename, payload, counts = await asyncio.to_thread(db_backup.build_backup)
    except Exception:
        logger.exception("Не удалось собрать резервную копию базы")
        return False
    caption = db_backup.backup_caption(filename, payload, counts)
    sent = await api.send_file(ADMIN_USER_ID, filename, payload, caption)
    if not sent:
        logger.error("Резервная копия %s не отправлена в MAX", filename)
        try:
            from utils import notify

            await notify.send_warning(
                api, ADMIN_USER_ID,
                "⚠️ Резервная копия за сегодня не отправлена — смотри лог бота.",
            )
        except Exception:
            logger.exception("Не удалось предупредить админа о неудачном бэкапе")
    return sent


def _webhook_thread() -> None:
    asyncio.run(_webhook_watchdog_loop())


async def _reset_webhook(api: MaxAPI, webhook_url: str, secret: Optional[str] = None) -> bool:
    """Пересоздаёт подписку на вебхук: удаляет старые и регистрирует свежую.

    У бота может остаться подписка с прежним секретом. MAX тогда присылает апдейты
    с чужим заголовком X-Max-Bot-Api-Secret, наш обработчик отвечает 403, и бот
    молчит, хотя приложение работает. Поэтому подписки удаляются и создаётся одна.
    """
    secret = secret or WEBHOOK_SECRET
    subs = await api.get_subscriptions()
    if "error" not in subs:
        for sub in subs.get("subscriptions") or []:
            url = str(sub.get("url") or "")
            if not url:
                continue
            try:
                await api.delete_subscription(url)
                logger.info("Удалена старая подписка MAX: %s", url)
            except Exception:
                logger.exception("Не удалось удалить подписку %s", url)

    ok = await api.set_webhook(webhook_url, secret)
    if ok:
        logger.info("Вебхук %s: OK", webhook_url)
    else:
        logger.error(
            "Вебхук %s: FAIL. Если в ошибке CERTIFICATE_VERIFY_FAILED — "
            "см. docs/AMVERA-DEPLOY.md, раздел 3 (сертификаты НУЦ Минцифры)",
            webhook_url,
        )
    await _log_webhook_state(api)
    return ok


async def _log_webhook_state(api: MaxAPI) -> None:
    """Пишет в лог, какие подписки на вебхук реально зарегистрированы у MAX."""
    try:
        subs = await api.get_subscriptions()
    except Exception:
        logger.exception("Не удалось прочитать подписки MAX")
        return
    if "error" in subs:
        logger.warning(
            "Не удалось прочитать подписки MAX: %s. Проверить можно в кабинете бота "
            "(Настройки → Вебхуки).",
            subs.get("error"),
        )
        return
    items = subs.get("subscriptions") or []
    if not items:
        logger.error(
            "У MAX НЕТ подписок на вебхук — апдейты приходить не будут. "
            "Вебхук перерегистрируется автоматически в течение 15 минут."
        )
        return
    for sub in items:
        logger.info(
            "Подписка MAX: url=%s, типы=%s",
            sub.get("url"),
            ", ".join(sub.get("update_types") or []) or "—",
        )


async def _ensure_webhook(api: MaxAPI, webhook_url: str, secret: str) -> bool:
    """Проверяет подписку на вебхук и перерегистрирует её при необходимости.

    MAX может снять подписку (например, после серии неудачных доставок) — тогда
    апдейты не приходят и бот молчит, хотя приложение работает. Возвращает True,
    если подписка на нужный URL есть (или успешно создана).
    """
    subs = await api.get_subscriptions()
    if "error" not in subs:
        items = subs.get("subscriptions") or []
        for sub in items:
            if str(sub.get("url") or "").rstrip("/") == webhook_url.rstrip("/"):
                return True
        if items:
            logger.warning(
                "Подписка на %s не найдена (есть: %s) — регистрирую заново",
                webhook_url,
                ", ".join(str(s.get("url")) for s in items),
            )
        else:
            logger.warning("У MAX нет подписок на вебхук — регистрирую %s", webhook_url)
    return await api.set_webhook(webhook_url, secret)


async def _webhook_watchdog_loop() -> None:
    """Раз в 15 минут проверяет, что подписка на вебхук на месте."""
    api = MaxAPI(BOT_TOKEN)
    webhook_url = f"{WEBHOOK_URL.rstrip('/')}/webhook"
    try:
        while True:
            await asyncio.sleep(WEBHOOK_CHECK_SECONDS)
            try:
                if await _ensure_webhook(api, webhook_url, WEBHOOK_SECRET):
                    logger.debug("Вебхук в порядке: %s", webhook_url)
                else:
                    logger.error("Не удалось восстановить подписку на вебхук %s", webhook_url)
            except Exception:
                logger.exception("Ошибка проверки подписки на вебхук")
    finally:
        await api.close()


def _maintenance_thread() -> None:
    asyncio.run(_maintenance_loop())


async def _maintenance_loop() -> None:
    """Раз в сутки: предупреждаем о скором снятии, удаляем просроченные, снимаем продвижение."""
    from models import (
        autodelete_old_listings,
        expire_promotions,
        purge_deleted_listings,
        purge_expired_attempts,
        purge_old_payments,
    )

    api = MaxAPI(BOT_TOKEN)
    try:
        while True:
            try:
                await _warn_about_expiring(api)
                n = autodelete_old_listings()
                expired = expire_promotions()
                logger.info("Автоудаление: %s, снято продвижение: %s", n, len(expired))
                if expired:
                    # Снимаем подсветку с постов, у которых продвижение закончилось
                    from handlers.seller import _sync_channel_posts

                    for listing_id in expired:
                        await _sync_channel_posts(api, listing_id)
                # Платёжные записи — раньше объявлений: пока платёж существует,
                # объявление нельзя удалить физически, только обезличить
                purge_old_payments(PAYMENTS_RETENTION_DAYS)
                # Срок хранения содержания снятых объявлений (Политика п. 6.5)
                purged = purge_deleted_listings(LISTINGS_RETENTION_DAYS)
                if purged["deleted"] or purged["anonymized"]:
                    logger.info(
                        "Хранение: удалено %s, обезличено %s",
                        purged["deleted"], purged["anonymized"],
                    )
                # Ключи попыток мини-приложения живут 10 минут; чистим, чтобы
                # таблица не росла с каждой отправкой
                expired_attempts = purge_expired_attempts()
                if expired_attempts:
                    logger.info("Ключи попыток: удалено истёкших %s", expired_attempts)
            except Exception:
                logger.exception("Ошибка обслуживания объявлений")
            await asyncio.sleep(DAY_SECONDS)
    finally:
        await api.close()


async def _warn_about_expiring(api: MaxAPI) -> int:
    """Предупреждает продавцов о том, что объявление скоро снимается."""
    from models import get_listings_expiring_soon, mark_expiry_warned

    warned = 0
    for listing in get_listings_expiring_soon(LISTING_EXPIRY_WARNING_DAYS):
        days_left = listing.get("days_left")
        when = f"через {days_left} дн." if days_left and days_left > 0 else "сегодня"
        try:
            delivered = await notify.send_service(
                api, listing["seller_id"],
                (
                    f"⏳ Объявление «{listing['title']}» снимается {when}.\n\n"
                    f"Объявления живут {LISTING_AUTODELETE_DAYS} дней. "
                    "Если товар ещё актуален, подай объявление заново."
                ),
            )
        except Exception:
            logger.exception("Не удалось предупредить продавца %s", listing.get("seller_id"))
            continue
        if not delivered:
            # Отправка не удалась — не помечаем, попробуем в следующий прогон
            logger.warning(
                "Предупреждение о снятии не доставлено продавцу %s", listing.get("seller_id")
            )
            continue
        mark_expiry_warned(listing["listing_id"])
        warned += 1
    if warned:
        logger.info("Предупреждений об истечении отправлено: %s", warned)
    return warned


def _summary_thread() -> None:
    asyncio.run(_hourly_summary_loop())


def _build_summary() -> tuple[str, bool]:
    """Текст сводки и признак «есть о чём сообщать» (реализация — utils.summary)."""
    from utils.summary import build_summary

    return build_summary()


def _summary_is_due(has_news: bool, last_quiet_at: float, now: float) -> bool:
    """Сводка без новостей отправляется не чаще раза в сутки."""
    from utils.summary import summary_is_due

    return summary_is_due(has_news, last_quiet_at, now)


async def _hourly_summary_loop() -> None:
    """Раз в час присылает админу сводку, но только если есть о чём сообщить.

    Сводку можно выключить в админке («⚙️ Настройки» → «📊 Сводка раз в час»):
    флаг хранится в БД, поэтому переживает перезапуск.
    """
    from models import get_hourly_summary, is_muted

    last_quiet_at = time.time()  # первую «тихую» сводку — не раньше чем через сутки
    api = MaxAPI(BOT_TOKEN)
    try:
        await asyncio.sleep(60)  # дать приложению подняться
        while True:
            try:
                if not get_hourly_summary(ADMIN_USER_ID):
                    logger.info("Часовая сводка выключена в настройках — пропущена")
                else:
                    text, has_news = _build_summary()
                    now = time.time()
                    if not _summary_is_due(has_news, last_quiet_at, now):
                        logger.info("Сводка пропущена: очередь пуста, новых жалоб нет")
                    elif is_muted(ADMIN_USER_ID):
                        logger.info("У админа включён тихий режим — сводка пропущена")
                    else:
                        # Сводка — сервисное сообщение: «ОК» и автоудаление при действии
                        await notify.send_service(api, ADMIN_USER_ID, text)
                        if not has_news:
                            last_quiet_at = now
            except Exception:
                logger.exception("Ошибка сводки")
            await asyncio.sleep(HOUR_SECONDS)
    finally:
        await api.close()


def create_app() -> web.Application:
    from handlers import miniapp_api

    app = web.Application(client_max_size=12 * 1024 * 1024)
    app.router.add_post("/webhook", handle_webhook)
    app.router.add_post("/payments/{provider}", handle_payment_notification)
    app.router.add_post("/", handle_root_post)
    app.router.add_get("/pay/{result}", handle_pay_result)
    app.router.add_post("/pay/email", handle_pay_email)
    app.router.add_get("/legal", handle_legal_doc)
    app.router.add_get("/legal/", handle_legal_doc)
    app.router.add_get("/legal/{doc}", handle_legal_doc)
    app.router.add_get("/guide", handle_guide)
    app.router.add_get("/moderator-guide", handle_guide)
    app.router.add_get("/static/{file}", handle_shared_static)
    # Мини-приложение «Подать объявление»: страница и её API на том же домене
    app.router.add_get("/app", miniapp_api.handle_index)
    app.router.add_get("/app/", miniapp_api.handle_index)
    app.router.add_get("/app/{file}", miniapp_api.handle_static)
    app.router.add_get("/api/miniapp/build", miniapp_api.handle_build)
    app.router.add_get("/api/miniapp/ping", miniapp_api.handle_ping)
    app.router.add_get("/api/miniapp/dicts", miniapp_api.handle_dicts)
    app.router.add_get("/api/miniapp/catalog", miniapp_api.handle_catalog)
    app.router.add_get("/api/miniapp/my", miniapp_api.handle_my)
    app.router.add_get("/api/miniapp/listing/{id}", miniapp_api.handle_listing_detail)
    app.router.add_post("/api/miniapp/photos", miniapp_api.handle_photos)
    app.router.add_post("/api/miniapp/consent", miniapp_api.handle_consent)
    app.router.add_post("/api/miniapp/submit", miniapp_api.handle_submit)
    app.router.add_post("/api/miniapp/update", miniapp_api.handle_update)
    app.router.add_post("/api/miniapp/delete", miniapp_api.handle_delete)
    app.router.add_post("/api/miniapp/promote", miniapp_api.handle_promote)
    app.router.add_post("/api/miniapp/payments/sync", miniapp_api.handle_payments_sync)
    app.router.add_post("/api/miniapp/repeat", miniapp_api.handle_repeat)
    app.router.add_get("/", lambda r: web.Response(text="bot is alive"))
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app


def _setup_logging() -> None:
    """Логи — в stdout: в панели Amvera показывается именно он.

    `basicConfig` по умолчанию пишет в stderr, и снаружи это выглядело как
    «приложение не запускается, в логах пусто»: виден был только баннер aiohttp
    (он печатается в stdout), а наши записи — нет.
    """
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%d.%m %H:%M:%S")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    # Доступ к каждой странице не нужен: он забивает лог и прячет ошибки
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def _log_uncaught(exc_type, exc, tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    logger.critical("Необработанная ошибка", exc_info=(exc_type, exc, tb))


def _log_thread_uncaught(args) -> None:
    """Падение фонового потока раньше уходило в stderr и терялось."""
    name = getattr(getattr(args, "thread", None), "name", "?")
    logger.critical(
        "Необработанная ошибка в потоке %s", name,
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


if __name__ == "__main__":
    _setup_logging()
    faulthandler.enable()
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_thread_uncaught
    # Первая строка в stdout: если её не видно, значит контейнер не дошёл до запуска
    print(f"bot: запуск, порт {PORT}, версия {APP_VERSION}", flush=True)
    app = create_app()
    web.run_app(app, host="0.0.0.0", port=PORT)
