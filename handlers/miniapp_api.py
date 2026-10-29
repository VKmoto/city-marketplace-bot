"""HTTP API мини-приложения «Подать объявление» (MAX WebApp).

Мини-приложение — это обычная веб-страница, открытая внутри MAX: она присылает
подписанные данные запуска (`X-Init-Data`) и работает с нашим API. Здесь только
HTTP-слой: валидация, проверка согласия и передача в те же модели, что использует
бот, чтобы модерация и публикация оставались едиными.
"""
import hashlib
import json
import logging
import re
import time
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Optional

from aiohttp import web

from config import (
    BOT_TOKEN,
    LEGAL_VERSION,
    MAX_CITIES_PER_LISTING,
    MAX_PHOTOS_PER_LISTING,
    PIN_PRICES,
    PROMOTION_ENABLED,
    PROMOTION_PRICES,
    WEBHOOK_URL,
)
from models import (
    add_listing_photo,
    attach_listing_to_channel,
    can_create_listing,
    create_listing,
    create_payment,
    add_listing_channel,
    remove_listing_channel,
    delete_listing,
    get_active_channels,
    get_category,
    get_category_path,
    get_channel_pin,
    get_listing,
    get_listing_channels,
    get_listing_cities,
    get_listing_channel_ids,
    get_listing_mids,
    get_listing_photos,
    get_listing_post_targets,
    get_payment,
    get_pending_payment_for,
    get_pending_payments_for_user,
    get_pins_for_listings,
    get_listing_pins,
    get_root_categories,
    get_seller_listings,
    get_subcategories,
    has_full_consent,
    is_user_blocked,
    log_action,
    mark_payment_cancelled,
    replace_listing_photos,
    send_listing_to_moderation,
    set_payment_external_id,
    set_user_consents,
    update_listing_field,
    upsert_user,
)
from utils import audit, miniapp, notify
from utils import payments as payment_api
from utils.common import (
    extract_phone,
    fmt_price,
    photo_display_url,
    photo_payload_for_storage,
    photo_token,
    published_photo_urls,
)
from utils.search_parser import parse_search_query
from utils.validation import (
    DESCRIPTION_MAX,
    TITLE_MAX,
    TITLE_MIN,
    clean_query,
    clean_text,
    parse_price,
    valid_contact,
    valid_description,
    valid_title,
)

logger = logging.getLogger("bot.miniapp")

MINIAPP_DIR = Path(__file__).resolve().parent.parent / "miniapp"
STATIC_FILES = {"app.css", "app.js"}
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_PHOTOS = MAX_PHOTOS_PER_LISTING
CATALOG_PAGE = 20

STATUS_TEXT = {
    "pending": "На модерации",
    "active": "Активно",
    "paused": "На паузе",
    "sold": "Продано",
    "rejected": "Отклонено",
    "deleted": "Удалено",
}

# «Подать заново» доступно только для завершённых объявлений
REPEATABLE_STATUSES = ("sold", "rejected")

# Метка сборки страницы. Это единственное место, где она задана: в index.html
# вместо номера стоит `__BUILD__`, и handle_index подставляет его в ссылки на
# CSS/JS. Раньше номер правили руками в двух файлах, и они разъезжались — тогда
# /api/miniapp/build показывал не ту сборку, которая реально отдаётся.
BUILD = "2026-10-29-b"


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(data, status=status,
                             dumps=lambda obj: json.dumps(obj, ensure_ascii=False))


def _error(message: str, status: int = 400, code: str = "invalid") -> web.Response:
    return _json({"error": code, "message": message}, status=status)


# Ключ попытки от клиента: UUID или что-то похожее. Всё остальное игнорируем —
# такие значения уходят в ключ Redis, лишние символы там ни к чему.
_ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _attempt_key(info: dict, body: dict) -> str:
    """Ключ попытки отправки: от клиента, иначе — отпечаток содержимого формы.

    Новые клиенты присылают `attempt_id`, который создаётся на нажатие «Отправить»
    и живёт до определённого ответа: повтор после таймаута не создаст второе
    объявление, а исправленная форма — это уже новая попытка. Старые клиенты
    `attempt_id` не знают: для них ключ — хеш содержимого плюс `query_id`, так что
    двойной тап с тем же текстом склеивается, а любая правка даёт новую попытку.
    """
    user_id = info["user_id"]
    raw = body.get("attempt_id")
    if isinstance(raw, str) and _ATTEMPT_ID_RE.match(raw.strip()):
        return f"attempt:{user_id}:{raw.strip()}"
    canonical = {
        "query_id": info.get("query_id") or "",
        "cities": body.get("cities"),
        "category_id": body.get("category_id"),
        "title": body.get("title"),
        "price": body.get("price"),
        "description": body.get("description"),
        "contact": body.get("contact"),
        "photos": [
            item.get("token") if isinstance(item, dict) else item
            for item in (body.get("photos") or [])
        ],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:32]
    return f"attempt:{user_id}:h:{digest}"


def _price_from(value) -> tuple[Optional[float], Optional[str]]:
    """Цена из формы: пустое поле — это «бесплатно».

    Подсказка под полем обещает «оставьте пустым — бесплатно», поэтому пустую
    строку принимаем как 0. Отдельно от `parse_price`, который пустоту отвергает:
    в боте бесплатность выбирают кнопкой, и там пустой ввод — ошибка.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0.0, None
    return parse_price(value)


def _photo_payloads(raw) -> list[dict]:
    """Payload'ы фото из формы — в том виде, в каком их примет MAX.

    Из формы приходят `{"token": ...}` после загрузки. Но при правке фотографии
    возвращаются из базы как есть, а там бывает и `{"url": ...}` (ссылка без
    токена — так сохраняют фото из сообщений), и просто строка-токен. Раньше
    фильтр требовал только `token`, и такие фото молча выпадали: правка оставляла
    объявление без картинок.
    """
    result: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            if item.strip():
                result.append({"token": item.strip()})
            continue
        if isinstance(item, dict):
            stored = photo_payload_for_storage(item)
            # Только то, что MAX примет при отправке: token или ссылка. Иначе в
            # базе окажется мусор, и пост уйдёт без картинки.
            if stored and ("token" in stored or "url" in stored):
                result.append(stored)
    return result


def _dedupe_rows(rows: list[dict]) -> list[dict]:
    """Одно объявление — одна строка: при склейке нескольких каналов бывают дубли."""
    seen: set = set()
    result: list[dict] = []
    for row in rows:
        listing_id = row.get("listing_id")
        if listing_id in seen:
            continue
        seen.add(listing_id)
        result.append(row)
    return result


def api_view(func):
    """Общая обёртка: подпись, ошибки и логи — в одном месте."""

    @wraps(func)
    async def wrapper(request: web.Request) -> web.Response:
        try:
            return await func(request)
        except miniapp.MiniAppAuthError as exc:
            logger.info("Мини-приложение: отказ авторизации (%s)", exc)
            return _error("Не удалось подтвердить данные запуска. Откройте приложение заново.",
                          status=401, code="unauthorized")
        except web.HTTPException:
            raise
        except Exception:
            logger.exception("Ошибка API мини-приложения: %s", request.path)
            return _error("Внутренняя ошибка. Попробуйте позже.", status=500, code="server")

    return wrapper


def _auth(request: web.Request) -> dict:
    """Проверяет подпись и возвращает данные пользователя."""
    init_data = request.headers.get("X-Init-Data") or request.query.get("init_data") or ""
    return miniapp.validate_init_data(init_data, BOT_TOKEN)


def _remember_user(user_id: int) -> None:
    try:
        upsert_user(user_id, None)
    except Exception:
        logger.exception("Не удалось обновить пользователя %s из мини-приложения", user_id)


# Ссылки на изображения в MAX временные, поэтому их нельзя хранить в базе:
# запрашиваем актуальные у API и держим недолго в памяти.
_listing_photo_cache: dict[int, tuple[list[str], float]] = {}
PHOTO_URL_TTL = 600.0  # секунд


def _message_body(message) -> dict:
    """Тело сообщения из ответа MAX в любой из встречающихся обёрток.

    `GET /messages` возвращает элементы, у которых поля (`mid`, `attachments`) лежат
    либо в `message.body`, либо прямо в `message`, либо в самом элементе. Разбираем
    все три варианта, иначе ссылки на фото «теряются» на ровном месте.
    """
    if not isinstance(message, dict):
        return {}
    inner = message.get("message")
    if isinstance(inner, dict):
        body = inner.get("body")
        if isinstance(body, dict):
            return body
        return inner
    body = message.get("body")
    if isinstance(body, dict):
        return body
    return message


def _message_image_urls(message) -> list[str]:
    """Ссылки на изображения в порядке вложений одного сообщения."""
    urls: list[str] = []
    for attachment in _message_body(message).get("attachments") or []:
        if not isinstance(attachment, dict):
            continue
        if attachment.get("type") not in ("image", "photo"):
            continue
        url = photo_display_url(attachment.get("payload"))
        if url:
            urls.append(url)
    return urls


async def _fresh_photo_urls(api, listing_ids: list[int]) -> dict[int, list[str]]:
    """Свежие ссылки на фото по объявлениям: {listing_id: [url, url, ...]}.

    Порядок ссылок совпадает с порядком сохранённых фото. Сопоставляем сначала по
    токену, а если токена в базе нет — по порядку вложений в опубликованном посте:
    у фото, присланных пользователем, иногда сохраняется только ссылка.
    """
    if not listing_ids or api is None:
        logger.info("Ссылки на фото: API недоступен, пропускаю (%s)", bool(api))
        return {}
    now = time.monotonic()
    result: dict[int, list[str]] = {}
    need: list[int] = []
    for listing_id in listing_ids:
        cached = _listing_photo_cache.get(listing_id)
        if cached and cached[1] > now:
            result[listing_id] = list(cached[0])
        else:
            need.append(listing_id)
    if not need:
        return result

    mids_map = get_listing_mids(need)
    all_mids = sorted({str(mid) for mids in mids_map.values() for mid in mids})
    messages: list[dict] = []
    if all_mids:
        try:
            messages = await api.get_messages(all_mids)
        except Exception:
            logger.exception("Не удалось получить сообщения для ссылок на фото")
            messages = []
    token_to_url: dict[str, str] = {}
    urls_by_mid: dict[str, list[str]] = {}
    for message in messages:
        token_to_url.update(published_photo_urls(message))
        body = _message_body(message)
        mid = body.get("mid")
        if mid:
            urls_by_mid[str(mid)] = _message_image_urls(message)
    logger.info(
        "Ссылки на фото: объявлений %s, постов %s, сообщений %s, ссылок по токену %s",
        len(need), len(all_mids), len(messages), len(token_to_url),
    )

    for listing_id in need:
        photos = get_listing_photos(listing_id)
        ordered: list[str] = []
        for mid in mids_map.get(listing_id, []):
            for url in urls_by_mid.get(str(mid), []):
                if url not in ordered:
                    ordered.append(url)
        urls: list[str] = []
        for index, payload in enumerate(photos):
            token = _payload_token(payload)
            url = token_to_url.get(token, "") if token else ""
            if not url and index < len(ordered):
                url = ordered[index]
            urls.append(url)
        result[listing_id] = urls
        # Пустой результат не кэшируем: пока объявление на модерации поста ещё нет,
        # ссылок нет ни одной. Если запомнить эту пустоту на 10 минут, после
        # одобрения мини-приложение продолжит показывать заглушку.
        if photos and any(urls):
            _listing_photo_cache[listing_id] = (list(urls), now + PHOTO_URL_TTL)
        if photos and not any(urls):
            logger.warning(
                "Ссылки на фото: у объявления %s %s фото, но ссылок нет (ключи payload: %s)",
                listing_id, len(photos), [sorted(p)[:4] for p in photos if isinstance(p, dict)][:2],
            )
    return result


def _payload_token(payload) -> str:
    """Токен изображения из сохранённого payload (плоский или вложенный)."""
    token = photo_token(payload)
    if isinstance(token, dict):
        value = token.get("token")
        if isinstance(value, str) and value:
            return value
    return ""


def _photo_url(payload) -> Optional[str]:
    """Ссылка на фото для превью в каталоге (если MAX её отдал)."""
    return photo_display_url(payload)


def _category_tree(limit_depth: int = 3) -> list[dict]:
    """Дерево категорий для формы: вложенность ограничена, чтобы JSON был лёгким."""

    def node(row: dict, depth: int) -> dict:
        children = []
        if depth < limit_depth:
            children = [node(child, depth + 1) for child in get_subcategories(row["category_id"])]
        return {
            "id": row["category_id"],
            "name": row["name"],
            "children": children,
        }

    return [node(row, 1) for row in get_root_categories()]


# ==================== Роуты ====================

async def handle_index(request: web.Request) -> web.Response:
    """Отдаёт страницу мини-приложения (тот же домен, что и API).

    Номер сборки подставляем в ссылки на CSS/JS из одного места (`BUILD`), чтобы
    `?v=` в странице и ответ `/api/miniapp/build` не могли разойтись.
    """
    index = MINIAPP_DIR / "index.html"
    if not index.exists():
        return web.Response(status=404, text="miniapp not built")
    html = index.read_text(encoding="utf-8").replace("__BUILD__", BUILD)
    return web.Response(
        text=html, content_type="text/html", headers={"Cache-Control": "no-store"},
    )


async def handle_static(request: web.Request) -> web.Response:
    name = request.match_info.get("file", "")
    if name not in STATIC_FILES:
        return web.Response(status=404, text="not found")
    path = MINIAPP_DIR / name
    if not path.exists():
        return web.Response(status=404, text="not found")
    return web.FileResponse(path, headers={"Cache-Control": "no-store"})


async def handle_build(request: web.Request) -> web.Response:
    """Какая сборка страницы сейчас в работе — без подписи, это не данные человека."""
    from config import APP_VERSION

    return _json({"build": BUILD, "app_version": APP_VERSION})


@api_view
async def handle_ping(request: web.Request) -> web.Response:
    info = _auth(request)
    _remember_user(info["user_id"])
    return _json({
        "ok": True,
        "user_id": info["user_id"],
        "chat_type": info["chat_type"],
        "consent": has_full_consent(info["user_id"], LEGAL_VERSION),
        "legal_version": LEGAL_VERSION,
    })


@api_view
async def handle_dicts(request: web.Request) -> web.Response:
    _auth(request)
    channels = [ch for ch in get_active_channels() if ch["is_active"]]
    # `accepts` — принимает ли город новые объявления. Пауза останавливает только
    # приём: каталог по такому городу должен продолжать работать, поэтому в
    # справочнике он есть, а в форме подачи — нет.
    cities = [
        {
            "id": ch["channel_id"],
            "title": ch["title"],
            "city": ch["city"],
            "accepts": not ch["is_paused"],
        }
        for ch in channels
    ]
    catalog_cities: list[str] = []
    for name in sorted({_channel_name(ch) for ch in channels} - {""}):
        catalog_cities.append(name)
    return _json({
        "cities": cities,
        "catalog_cities": catalog_cities,
        "categories": _category_tree(),
        "promote": {
            # Цены для диалога «Выделить»: одинаковый набор сроков у двух услуг
            "highlight": [
                {"days": days, "price": price}
                for days, price in sorted(PROMOTION_PRICES.items())
            ] if PROMOTION_ENABLED else [],
            "pin": [
                {"days": days, "price": price}
                for days, price in sorted(PIN_PRICES.items())
            ],
        },
        "limits": {
            "cities": MAX_CITIES_PER_LISTING,
            "photos": MAX_PHOTOS,
            "title_min": TITLE_MIN,
            "title_max": TITLE_MAX,
            "description_max": DESCRIPTION_MAX,
        },
    })


@api_view
async def handle_catalog(request: web.Request) -> web.Response:
    _auth(request)
    query = clean_query(request.query.get("q") or "")
    category_id = _int(request.query.get("category"))
    city_title = clean_text(request.query.get("city") or "", 80)
    similar_to = _int(request.query.get("similar_to"))
    words, exclude = parse_search_query(query) if query else ([], [])

    from models import search_listings_across_channels, search_listings_in_channel

    header = None
    rows: list[dict] = []
    if similar_to:
        # «Похожие объявления» — это каталог с включёнными всеми городами и
        # категорией исходного объявления: раздел целиком (узел и вложенные) плюс
        # все города. Само объявление из подборки не убираем — оно тоже подходит.
        source = get_listing(similar_to)
        if not source:
            return _error("Объявление не найдено.", status=404, code="not_found")
        similar_category = source.get("category_id")
        category_ids = None
        if similar_category:
            from models import get_category_descendants

            category_ids = get_category_descendants(similar_category) or [similar_category]
        rows = search_listings_across_channels(
            None if category_ids else similar_category,
            limit=CATALOG_PAGE, category_ids=category_ids,
        )
        rows = _dedupe_rows(rows)[:CATALOG_PAGE]
        category = get_category(similar_category) or {}
        subtitle = category.get("name") or ""
        if subtitle:
            subtitle += " · все города"
        header = {"title": "Похожие объявления", "subtitle": subtitle}
    else:
        # Пауза канала останавливает приём новых объявлений, но не показ уже
        # опубликованных — поэтому в каталоге участвуют все активные каналы.
        channels = [ch for ch in get_active_channels() if ch["is_active"]]
        if city_title:
            channels = [ch for ch in channels if _channel_name(ch) == city_title]

        # Категория-раздел: показываем и сам узел, и всё вложенное — как «всё в разделе»
        # в боте, иначе выбрав «Одежда» человек не увидит «Женское» и «Детское»
        category_ids = None
        if category_id:
            from models import get_category_descendants

            category_ids = get_category_descendants(category_id) or [category_id]

        if city_title:
            # В городе может быть несколько каналов (например, районы) — собираем
            # все. Города нет вовсе — отдаём пусто, а не весь каталог: иначе фильтр
            # молча перестаёт фильтровать.
            rows = []
            for channel in channels:
                rows.extend(search_listings_in_channel(
                    channel["channel_id"], None if category_ids else category_id,
                    words or None, exclude or None,
                    limit=CATALOG_PAGE, category_ids=category_ids,
                ))
            rows = _dedupe_rows(rows)[:CATALOG_PAGE]
        else:
            rows = search_listings_across_channels(
                None if category_ids else category_id,
                words or None, exclude or None,
                limit=CATALOG_PAGE, category_ids=category_ids,
            )

    listing_ids = [row["listing_id"] for row in rows]
    cities_map = get_listing_cities(listing_ids)
    photo_map = await _fresh_photo_urls(request.app.get("max_api"), listing_ids)
    items = []
    for row in rows:
        urls = photo_map.get(row["listing_id"], [])
        items.append({
            "id": row["listing_id"],
            "title": row["title"],
            "price": float(row["price"]) if row.get("price") is not None else None,
            "price_text": fmt_price(row.get("price")),
            "description": (row.get("description") or "")[:200],
            "cities": cities_map.get(row["listing_id"], []),
            "photo": next((url for url in urls if url), None),
            "promoted": bool(row.get("is_promoted")),
        })
    return _json({
        "items": items, "query": query, "city": city_title, "header": header,
    })


@api_view
async def handle_payments_sync(request: web.Request) -> web.Response:
    """Сверяет незакрытые заявки продавца с ЮKassa и включает оплаченные.

    Услуга включалась только уведомлением банка. Если уведомление не дошло (адрес не
    настроен в кабинете, задержка, сеть), деньги списаны, а объявление не выделено —
    ровно то, что видел продавец. Приложение зовёт этот обработчик сразу после
    возврата из оплаты, поэтому услуга включается даже без вебхука.
    """
    info = _auth(request)
    user_id = info["user_id"]
    _remember_user(user_id)
    api = request.app.get("max_api")
    if api is None or not payment_api.yookassa_enabled():
        return _json({"checked": 0, "activated": 0})

    pending = get_pending_payments_for_user(user_id)
    if not pending:
        return _json({"checked": 0, "activated": 0})

    from utils.billing import activate_paid_payment

    activated = 0
    for payment in pending:
        external_id = str(payment.get("external_id") or "")
        if not external_id or external_id.startswith("p"):
            # «p…» — локальная заготовка: платёж у провайдера так и не создался
            continue
        confirmed = await payment_api.fetch_yookassa_payment(external_id)
        if not confirmed or confirmed.get("status") != "succeeded":
            continue
        amount = (confirmed.get("amount") or {}).get("value")
        try:
            if amount is not None and float(payment["amount"]) != float(
                str(amount).replace(",", ".")
            ):
                logger.warning(
                    "Сверка оплаты: сумма не совпала у заявки #%s", payment["payment_id"]
                )
                continue
        except (TypeError, ValueError):
            pass
        if await activate_paid_payment(api, payment):
            activated += 1
            logger.info("Оплата подтверждена сверкой, заявка #%s", payment["payment_id"])
    return _json({"checked": len(pending), "activated": activated})


@api_view
async def handle_my(request: web.Request) -> web.Response:
    info = _auth(request)
    _remember_user(info["user_id"])
    rows = [row for row in get_seller_listings(info["user_id"]) if row["status"] != "deleted"]
    # Выделенные — сверху, в порядке очереди выделения: так продавец сразу видит,
    # что оплаченная услуга работает
    rows.sort(key=lambda row: (
        0 if row.get("is_promoted") else 1,
        row.get("promoted_at") or datetime.max,
    ))
    listing_ids = [row["listing_id"] for row in rows]
    cities_map = get_listing_cities(listing_ids)
    channels_map = get_listing_channels(listing_ids)
    pins = get_pins_for_listings(listing_ids)
    # Ссылки на фото временные — берём свежие у MAX, как и в каталоге
    photo_map = await _fresh_photo_urls(request.app.get("max_api"), listing_ids)
    items = []
    for row in rows:
        urls = photo_map.get(row["listing_id"], [])
        pin = pins.get(row["listing_id"]) or {}
        promoted_until = row.get("promoted_until")
        pinned_until = pin.get("until")
        items.append({
            "id": row["listing_id"],
            "title": row["title"],
            "price_text": fmt_price(row.get("price")),
            "status": row["status"],
            "status_text": STATUS_TEXT.get(row["status"], row["status"]),
            "cities": cities_map.get(row["listing_id"], []),
            "channels": channels_map.get(row["listing_id"], []),
            "photo": next((url for url in urls if url), None),
            "promoted_until": promoted_until.isoformat() if promoted_until else None,
            "pinned_until": pinned_until.isoformat() if pinned_until else None,
        })
    return _json({"items": items})


@api_view
async def handle_photos(request: web.Request) -> web.Response:
    _auth(request)
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "file":
        return _error("Пришлите файл в поле file.")
    filename = clean_text(field.filename or "photo.jpg", 80) or "photo.jpg"
    content = await field.read(decode=False)
    if not content:
        return _error("Пустой файл.")
    if len(content) > MAX_PHOTO_BYTES:
        return _error("Фото больше 10 МБ — пришлите файл поменьше.")
    api = request.app.get("max_api")
    if api is None:
        return _error("Загрузка фото временно недоступна.", status=503, code="unavailable")
    payload = await api.upload_image(filename, content)
    if not payload:
        return _error("Не удалось загрузить фото. Попробуйте ещё раз.", status=502, code="upload")
    return _json({"payload": payload, "url": _photo_url(payload)})


@api_view
async def handle_listing_detail(request: web.Request) -> web.Response:
    """Объявление для карточки в мини-приложении.

    Своё отдаём всегда (форма правки), чужое — только если оно опубликовано или ждёт
    модерации: иначе по номеру можно было бы вытащить отклонённое или снятое.
    """
    info = _auth(request)
    user_id = info["user_id"]
    listing_id = _int(request.match_info.get("id"))
    listing = get_listing(listing_id) if listing_id else None
    if not listing:
        return _error("Объявление не найдено.", status=404, code="not_found")

    is_owner = listing["seller_id"] == user_id
    channel_ids = get_listing_channel_ids(listing_id)
    if not is_owner and not channel_ids:
        return _error("Объявление не найдено.", status=404, code="not_found")

    photos = get_listing_photos(listing_id)
    fresh = await _fresh_photo_urls(request.app.get("max_api"), [listing_id])
    urls = fresh.get(listing_id, [])
    cities = get_listing_cities([listing_id]).get(listing_id, [])
    return _json({
        "listing": {
            "id": listing_id,
            "title": listing["title"],
            "price": float(listing["price"]) if listing.get("price") is not None else None,
            "price_text": fmt_price(listing.get("price")),
            "description": listing.get("description") or "",
            "contact": listing.get("contact_info") or "",
            # Готовая tel:-ссылка: в карточке телефон должен звонить, как в посте
            # канала. Пустая строка — в контакте нет телефона, показываем текстом.
            "phone_tel": extract_phone(listing.get("contact_info") or ""),
            "category_id": listing.get("category_id"),
            "category": _category_path_text(listing.get("category_id")),
            "status": listing["status"],
            "status_text": STATUS_TEXT.get(listing["status"], listing["status"]),
            "promoted": bool(listing.get("is_promoted")),
            "created_at": listing.get("created_at").isoformat() if listing.get("created_at") else None,
        },
        "cities": cities,
        "city_ids": channel_ids,
        "photos": [
            {"payload": payload, "url": urls[index] if index < len(urls) else ""}
            for index, payload in enumerate(photos)
        ],
        "is_owner": is_owner,
        "can_edit": is_owner,
        "can_repeat": is_owner and listing["status"] in REPEATABLE_STATUSES,
    })


def _channel_name(channel: dict) -> str:
    """Системное название канала («Москва»), а не имя в MAX.

    В MAX канал может называться «Объявления Москвы» — это только для админки.
    Продавец и покупатель видят стандартное имя из `city`.
    """
    return str(channel.get("city") or channel.get("title") or "").strip()


def _category_path_text(category_id) -> str:
    """Путь раздела строкой: «Недвижимость / Участки / Продать»."""
    if not category_id:
        return ""
    return " / ".join(node["name"] for node in get_category_path(int(category_id)))


@api_view
async def handle_update(request: web.Request) -> web.Response:
    """Правка своего объявления.

    Как и в боте: опубликованное объявление снимается с канала и уходит на повторную
    модерацию — иначе можно подменить цену или текст уже одобренного поста.
    """
    info = _auth(request)
    user_id = info["user_id"]
    _remember_user(user_id)
    try:
        body = await request.json()
    except Exception:
        return _error("Не удалось прочитать данные формы.")

    listing_id = _int(body.get("listing_id"))
    listing = get_listing(listing_id) if listing_id else None
    if not listing or listing["seller_id"] != user_id:
        return _error("Объявление не найдено.", status=404, code="not_found")
    if listing["status"] == "deleted":
        return _error("Объявление удалено — правка невозможна.", status=409, code="deleted")

    title, title_error = valid_title(body.get("title"))
    if title_error:
        return _error(title_error)
    price, price_error = _price_from(body.get("price"))
    if price_error:
        return _error(price_error)
    description, _note = valid_description(body.get("description"))
    contact, contact_error = valid_contact(body.get("contact"))
    if contact_error:
        return _error(contact_error)
    category_id = _int(body.get("category_id")) or listing.get("category_id")
    if not category_id or not get_category(category_id):
        return _error("Выберите категорию.")

    # Города можно менять и при правке: добавленный проходит модерацию в своём
    # канале, снятый теряет пост. Проверяем всё до записи, как и остальные поля.
    city_changes = None
    if isinstance(body.get("city_ids"), list):
        from utils.city_change import CityChangeError, plan_city_change

        current = [int(cid) for cid in get_listing_channel_ids(listing_id)]
        pinned = (get_pins_for_listings([listing_id]).get(listing_id) or {}).get(
            "channel_id"
        )
        try:
            city_changes = plan_city_change(
                body["city_ids"], current, get_active_channels(),
                pinned_channel=pinned, limit=MAX_CITIES_PER_LISTING,
            )
        except CityChangeError as error:
            # Клиентские ошибки (пустой набор, лимит, мусор во входных данных) — 400;
            # отказы по состоянию (город на паузе) — 409
            status = 400 if error.code in ("empty", "limit", "new_only", "bad_city") else 409
            return _error(error.message, status=status, code=error.code)

    # Все проверки — до первой записи: иначе отказ (например, из-за числа фото)
    # оставлял объявление с уже подменёнными полями.
    photos = body.get("photos")
    payloads = None
    if isinstance(photos, list):
        payloads = _photo_payloads(photos)
        if len(payloads) > MAX_PHOTOS:
            return _error(f"Фото может быть не больше {MAX_PHOTOS}.")
        if photos and not payloads:
            return _error("Не удалось прочитать фото — приложите их заново.")

    # Меняются ли сами поля объявления. Если нет и правка только про города,
    # существующие посты не трогаем: иначе выделенное объявление пропадает из всех
    # каналов на время повторной проверки, а оплаченное время идёт.
    fields_changed = _update_changes_fields(
        listing_id, listing, title, price, description, contact, category_id, payloads
    )

    update_listing_field(listing_id, "title", title)
    update_listing_field(listing_id, "price", price)
    update_listing_field(listing_id, "description", description)
    update_listing_field(listing_id, "contact_info", contact)
    update_listing_field(listing_id, "category_id", category_id)
    if payloads is not None:
        replace_listing_photos(listing_id, payloads)

    was_published = bool(get_listing_post_targets(listing_id))
    api = request.app.get("max_api")
    if city_changes and not fields_changed:
        # Только города: снятый теряет свой пост, добавленный ждёт проверки,
        # остальные города продолжают показывать объявление
        from handlers.seller import apply_city_changes

        try:
            await apply_city_changes(api, listing_id, city_changes, title)
        except Exception:
            logger.exception("Не удалось обновить города объявления %s", listing_id)
            return _error("Не удалось обновить города — попробуйте ещё раз.",
                          status=500, code="city_update")
    else:
        try:
            from handlers.seller import _hide_channel_posts, _notify_moderators_about_edit

            if api is not None:
                await _hide_channel_posts(api, listing_id)
            if city_changes:
                if api is not None:
                    from utils.billing import release_channel_pin

                    # Снятый город с платным закрепом: место в шапке возвращаем каналу
                    for cid in city_changes.get("pinned_removed", []):
                        await release_channel_pin(api, int(cid))
                for cid in city_changes["removed"]:
                    remove_listing_channel(listing_id, cid)
                for cid in city_changes["added"]:
                    add_listing_channel(listing_id, cid)
            if was_published or city_changes:
                send_listing_to_moderation(listing_id)
            if api is not None:
                await _notify_moderators_about_edit(api, listing_id, title)
        except Exception:
            logger.exception(
                "Не удалось отправить правку %s на повторную модерацию", listing_id
            )

    log_action(user_id, audit.ACTION_LISTING_EDIT, "listing", listing_id,
                     details="мини-приложение")
    return _json({
        "ok": True,
        "listing_id": listing_id,
        "remoderated": was_published or bool(city_changes),
        "city_ids": get_listing_channel_ids(listing_id),
    })


@api_view
async def handle_repeat(request: web.Request) -> web.Response:
    """«Подать заново»: копия проданного или отклонённого объявления."""
    info = _auth(request)
    user_id = info["user_id"]
    _remember_user(user_id)
    if is_user_blocked(user_id):
        return _error("Подача объявлений заблокирована администратором.", status=403,
                      code="blocked")
    if not has_full_consent(user_id, LEGAL_VERSION):
        return _error("Нужно согласие на обработку данных и принятие оферты.",
                      status=403, code="consent_required")
    if not can_create_listing(user_id):
        return _error("Достигнут лимит активных объявлений. Удалите одно из них.",
                      status=409, code="limit")

    try:
        body = await request.json()
    except Exception:
        return _error("Не удалось прочитать данные формы.")
    listing_id = _int(body.get("listing_id"))
    listing = get_listing(listing_id) if listing_id else None
    if not listing or listing["seller_id"] != user_id:
        return _error("Объявление не найдено.", status=404, code="not_found")
    if listing["status"] not in REPEATABLE_STATUSES:
        return _error("Заново можно подать только проданное или отклонённое объявление.",
                      status=409, code="status")

    channel_ids = get_listing_channel_ids(listing_id)
    if not channel_ids:
        return _error("У объявления нет городов — подайте новое.", status=409, code="cities")

    new_id = create_listing(
        seller_id=user_id,
        category_id=listing.get("category_id"),
        title=listing["title"],
        description=listing.get("description"),
        price=listing.get("price"),
        contact_info=listing.get("contact_info") or "",
        contact_shared=bool(listing.get("contact_shared")),
    )
    if not new_id:
        return _error("Не удалось сохранить объявление. Попробуйте ещё раз.", status=500,
                      code="save")
    for channel_id in channel_ids:
        attach_listing_to_channel(new_id, channel_id)
    for index, payload in enumerate(get_listing_photos(listing_id)):
        add_listing_photo(new_id, payload, index)

    log_action(user_id, audit.ACTION_LISTING_CREATED, "listing", new_id,
                     details=f"повтор объявления {listing_id}")
    await _notify_staff(request, new_id, listing["title"], listing.get("price"), channel_ids)
    logger.info("Мини-приложение: объявление %s подано заново (копия %s)",
                new_id, listing_id)
    return _json({"ok": True, "listing_id": new_id})


@api_view
async def handle_consent(request: web.Request) -> web.Response:
    """Отметки согласия из мини-приложения (те же две галочки, что в боте).

    Принимает одну отметку (`kind`) или сразу обе (`kinds`). Мини-приложение шлёт
    обе одним запросом: два параллельных запроса читали состояние до коммита
    другого, и первый ответ приходил с `consent: false` — человек видел ошибку и
    подтверждал со второго раза.
    """
    info = _auth(request)
    _remember_user(info["user_id"])
    try:
        body = await request.json()
    except Exception:
        return _error("Не удалось прочитать данные формы.")

    raw_kinds = body.get("kinds")
    if isinstance(raw_kinds, list):
        kinds = [str(kind).strip() for kind in raw_kinds]
    else:
        kinds = [(body.get("kind") or "").strip()]
    kinds = [kind for kind in kinds if kind in ("pd", "offer")]
    if not kinds:
        return _error("Неизвестный тип согласия.")

    accepted = bool(body.get("accepted"))
    if accepted:
        set_user_consents(info["user_id"], kinds, LEGAL_VERSION)
    else:
        from models import clear_user_consent

        for kind in kinds:
            clear_user_consent(info["user_id"], kind)
    return _json({
        "kinds": kinds,
        "accepted": accepted,
        "consent": has_full_consent(info["user_id"], LEGAL_VERSION),
    })


@api_view
async def handle_promote(request: web.Request) -> web.Response:
    """Платная услуга из мини-приложения: выделение или закреп в канале города.

    Возвращает ссылку на оплату ЮKassa — приложение откроет её в системном браузере.
    Сама услуга включится по уведомлению банка, тем же путём, что и оплата из бота
    (`utils.billing.apply_successful_payment`), поэтому логика одна.
    """
    info = _auth(request)
    user_id = info["user_id"]
    _remember_user(user_id)
    try:
        body = await request.json()
    except Exception:
        return _error("Не удалось прочитать данные формы.")

    listing_id = _int(body.get("listing_id"))
    listing = get_listing(listing_id) if listing_id else None
    if not listing or listing["seller_id"] != user_id:
        return _error("Объявление не найдено.", status=404, code="not_found")
    if listing["status"] != "active":
        return _error("Услуга доступна только для опубликованного объявления.",
                      status=409, code="not_published")

    option = str(body.get("option") or "").strip()
    if option == "highlight":
        kind, prices = "promotion", PROMOTION_PRICES
        if not PROMOTION_ENABLED:
            return _error("Выделение объявлений сейчас недоступно.",
                          status=503, code="disabled")
    elif option == "pin":
        kind, prices = "pin", PIN_PRICES
    else:
        return _error("Неизвестная услуга.")

    days = _int(body.get("days"))
    if days not in prices:
        return _error("Выберите срок услуги.")

    channel_id = None
    if option == "pin":
        channel_id = _int(body.get("channel_id"))
        channel_ids = [int(cid) for cid in get_listing_channel_ids(listing_id)]
        if not channel_id or channel_id not in channel_ids:
            return _error("Выберите город, в канале которого закрепить объявление.")
        busy = get_channel_pin(channel_id)
        if busy:
            until = busy.get("until")
            return _json({
                "error": "pin_busy",
                "message": "Место в шапке канала уже занято"
                           + (f" до {until:%d.%m.%Y %H:%M}" if until else "") + ".",
                "until": until.isoformat() if until else "",
            }, status=409)

    if not payment_api.yookassa_enabled():
        return _error("Оплата в приложении пока недоступна — оплатите из бота.",
                      status=503, code="payments_off")

    amount = prices[days]
    payment = get_pending_payment_for(listing_id, kind)
    if payment and (
        payment.get("days") != days
        or float(payment.get("amount") or 0) != float(amount)
        or (payment.get("channel_id") or None) != channel_id
    ):
        mark_payment_cancelled(payment["payment_id"])
        payment = None
    if payment:
        payment_id = payment["payment_id"]
    else:
        payment_id = create_payment(
            listing_id=listing_id,
            user_id=user_id,
            amount=amount,
            days=days,
            provider="yookassa",
            kind=kind,
            channel_id=channel_id,
        )
        payment = get_payment(payment_id) or {
            "payment_id": payment_id, "listing_id": listing_id,
            "amount": amount, "days": days,
        }

    # Ссылка возврата — на конкретную заявку: страница успеха предложит оставить
    # почту для чека и не даст подставить чужой платёж
    return_url = payment_api.pay_return_url(payment_id)
    created = await payment_api.create_yookassa_payment(
        payment,
        return_url=return_url,
        description=_payment_description(option, listing, days, channel_id),
    )
    url = ((created or {}).get("confirmation") or {}).get("confirmation_url")
    if not url:
        # Заявку не закрываем: ссылку не дал провайдер, а не человек. Повтор
        # переиспользует её, поэтому платёж не потеряется и дублей не будет.
        # В лог — всё, что нужно для разбора: без этого «не удалось создать
        # ссылку» не отличить от неверных ключей, пустого return_url и сбоя сети.
        logger.warning(
            "ЮKassa не дала ссылку на оплату: заявка #%s, %s, %s дн., сумма %s ₽, "
            "return_url=%r, провайдер включён=%s",
            payment_id, kind, days, amount, return_url,
            payment_api.yookassa_enabled(),
        )
        return _error(
            "Оплата сейчас не открылась. Попробуйте ещё раз через минуту — "
            "заявка уже создана.",
            status=502, code="pay",
        )
    if created.get("id"):
        set_payment_external_id(payment_id, created["id"])
    log_action(user_id, audit.ACTION_PAYMENT_CREATED, "payment", payment_id,
               details=f"{kind} из мини-приложения")
    return _json({
        "pay_url": url,
        "payment_id": payment_id,
        "amount": float(amount),
        "days": days,
    })


def _payment_description(option: str, listing: dict, days: int, channel_id) -> str:
    """Строка для чека: без служебных id — их видит покупатель в банке."""
    title = str(listing.get("title") or "")[:40]
    if option == "pin":
        return f"Закреп объявления «{title}» в канале на {days} дн."
    return f"Выделение объявления «{title}» на {days} дн."


@api_view
async def handle_submit(request: web.Request) -> web.Response:
    info = _auth(request)
    user_id = info["user_id"]
    _remember_user(user_id)

    if is_user_blocked(user_id):
        return _error("Подача объявлений заблокирована администратором.", status=403,
                      code="blocked")
    if not has_full_consent(user_id, LEGAL_VERSION):
        return _error("Нужно согласие на обработку данных и принятие оферты.",
                      status=403, code="consent_required")
    if not can_create_listing(user_id):
        return _error("Достигнут лимит активных объявлений. Удалите одно из них.",
                      status=409, code="limit")

    try:
        body = await request.json()
    except Exception:
        return _error("Не удалось прочитать данные формы.")

    channel_ids = body.get("cities") or []
    if not isinstance(channel_ids, list) or not channel_ids:
        return _error("Выберите хотя бы один город.")
    try:
        channel_ids = [int(cid) for cid in channel_ids[:MAX_CITIES_PER_LISTING]]
    except (TypeError, ValueError):
        return _error("Выберите хотя бы один город.")
    available = {
        ch["channel_id"]: ch for ch in get_active_channels()
        if ch["is_active"] and not ch["is_paused"]
    }
    if any(cid not in available for cid in channel_ids):
        return _error("Выбранный город сейчас не принимает объявления.")

    category_id = _int(body.get("category_id"))
    if not category_id or not get_category(category_id):
        return _error("Выберите категорию.")

    title, title_error = valid_title(body.get("title"))
    if title_error:
        return _error(title_error)
    price, price_error = _price_from(body.get("price"))
    if price_error:
        return _error(price_error)
    description, _note = valid_description(body.get("description"))
    contact, contact_error = valid_contact(body.get("contact"))
    if contact_error:
        return _error(contact_error)

    photos = body.get("photos") or []
    if not isinstance(photos, list) or len(photos) > MAX_PHOTOS:
        return _error(f"Фото может быть не больше {MAX_PHOTOS}.")
    photo_payloads = _photo_payloads(photos)
    if photos and not photo_payloads:
        return _error("Не удалось прочитать фото — приложите их заново.")

    # Метка попытки ставится здесь — после всех проверок. Раньше ключ занимался
    # первым, до валидации: любая ошибка в форме «съедала» попытку, и исправленную
    # форму нельзя было отправить десять минут.
    key = _attempt_key(info, body)
    claimed, existing = miniapp.claim_attempt(key)
    if not claimed:
        if existing:
            # Та же попытка уже создала объявление — отдаём его же (идемпотентный
            # повтор после таймаута или двойного тапа), а не ошибку.
            logger.info("Мини-приложение: повтор попытки, объявление %s уже создано", existing)
            return _json({"ok": True, "listing_id": existing, "duplicate": True})
        return _error("Отправляем — подождите пару секунд, объявление уже в работе.",
                      status=409, code="pending")

    listing_id = create_listing(
        seller_id=user_id,
        category_id=category_id,
        title=title,
        description=description,
        price=price,
        contact_info=contact,
        contact_shared=False,
    )
    if not listing_id:
        miniapp.release_attempt(key)
        return _error("Не удалось сохранить объявление. Попробуйте ещё раз.", status=500,
                      code="save")

    # Запоминаем объявление за попыткой сразу: если что-то ниже упадёт, повтор
    # вернёт это же объявление, а не создаст второе.
    miniapp.remember_attempt(key, listing_id)

    for channel_id in channel_ids:
        attach_listing_to_channel(listing_id, channel_id)
    for index, payload in enumerate(photo_payloads):
        add_listing_photo(listing_id, payload, index)

    log_action(user_id, audit.ACTION_LISTING_CREATED, "listing", listing_id,
                     details="мини-приложение")
    await _notify_staff(request, listing_id, title, price, channel_ids)
    logger.info("Мини-приложение: объявление %s создано пользователем %s", listing_id, user_id)
    return _json({"ok": True, "listing_id": listing_id})


def _update_changes_fields(
    listing_id: int,
    listing: dict,
    title: str,
    price,
    description: str,
    contact: str,
    category_id: int,
    payloads,
) -> bool:
    """Меняются ли поля объявления (фото сравниваем по токенам, а не по ссылкам).

    Нужно, чтобы отличить правку текста (повторная проверка во всех городах) от
    правки только городов (существующие посты не трогаем).
    """
    if title != (listing.get("title") or ""):
        return True
    try:
        if float(price or 0) != float(listing.get("price") or 0):
            return True
    except (TypeError, ValueError):
        return True
    if description != (listing.get("description") or ""):
        return True
    if contact != (listing.get("contact_info") or ""):
        return True
    try:
        if int(category_id) != int(listing.get("category_id") or 0):
            return True
    except (TypeError, ValueError):
        return True
    if payloads is not None:
        stored = [photo_token(photo) for photo in get_listing_photos(listing_id)]
        if [photo_token(photo) for photo in payloads] != stored:
            return True
    return False


@api_view
async def handle_delete(request: web.Request) -> web.Response:
    """Удаление своего объявления: снять посты из каналов и пометить удалённым.

    Тот же порядок, что в боте: сначала посты (best-effort), потом статус. Если
    пост снять не удалось, объявление всё равно уходит из каталога — иначе
    продавец не сможет его убрать.
    """
    info = _auth(request)
    user_id = info["user_id"]
    _remember_user(user_id)
    try:
        body = await request.json()
    except Exception:
        return _error("Не удалось прочитать данные формы.")

    listing_id = _int(body.get("listing_id"))
    listing = get_listing(listing_id) if listing_id else None
    if not listing or listing["seller_id"] != user_id:
        return _error("Объявление не найдено.", status=404, code="not_found")
    if listing["status"] == "deleted":
        return _json({"ok": True, "listing_id": listing_id, "already": True})

    api = request.app.get("max_api")
    if api is not None:
        # Платное объявление могло висеть в шапке канала: возвращаем шапку сразу,
        # а не через срок закрепа — человек вправе убрать своё объявление
        try:
            from utils.billing import release_channel_pin

            for pin in get_listing_pins(listing_id):
                await release_channel_pin(
                    api, int(pin["channel_id"]),
                    header_mid=str(pin.get("header_mid") or ""),
                )
        except Exception:
            logger.exception(
                "Не удалось вернуть шапку канала после удаления %s", listing_id
            )
        try:
            from handlers.seller import _hide_channel_posts

            await _hide_channel_posts(api, listing_id)
        except Exception:
            logger.exception("Не удалось снять посты объявления %s", listing_id)

    delete_listing(listing_id)
    log_action(user_id, audit.ACTION_LISTING_DELETE, "listing", listing_id,
               details="мини-приложение")
    logger.info("Мини-приложение: объявление %s удалено продавцом %s", listing_id, user_id)
    return _json({"ok": True, "listing_id": listing_id})


async def _notify_staff(request, listing_id: int, title: str, price, channel_ids: list[int]) -> None:
    """Сообщает владельцу и модераторам города, что в очереди новое объявление."""
    api = request.app.get("max_api")
    if api is None:
        return
    from config import ADMIN_USER_ID

    text = (
        "📥 Новое объявление в очереди (из мини-приложения)\n\n"
        f"📦 {title}\n💰 {fmt_price(price)}"
    )
    for channel_id in channel_ids:
        try:
            await notify.notify_channel_staff(api, channel_id, text)
        except Exception:
            logger.exception("Не удалось уведомить персонал канала %s", channel_id)
    if ADMIN_USER_ID:
        try:
            await notify.send_warning(api, ADMIN_USER_ID, text)
        except Exception:
            logger.exception("Не удалось уведомить админа о новом объявлении")


def _int(value) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def public_base_url() -> str:
    """Базовый адрес мини-приложения — его регистрируют в настройках бота."""
    base = (WEBHOOK_URL or "").rstrip("/")
    return f"{base}/app" if base else "/app"
