"""HTTP API мини-приложения «Подать объявление» (MAX WebApp).

Мини-приложение — это обычная веб-страница, открытая внутри MAX: она присылает
подписанные данные запуска (`X-Init-Data`) и работает с нашим API. Здесь только
HTTP-слой: валидация, проверка согласия и передача в те же модели, что использует
бот, чтобы модерация и публикация оставались едиными.
"""
import logging
import time
from functools import wraps
from pathlib import Path
from typing import Optional

from aiohttp import web

from config import BOT_TOKEN, LEGAL_VERSION, MAX_CITIES_PER_LISTING, MAX_PHOTOS_PER_LISTING, WEBHOOK_URL
from models import (
    add_listing_photo,
    attach_listing_to_channel,
    can_create_listing,
    create_listing,
    get_active_channels,
    get_category,
    get_category_path,
    get_listing,
    get_listing_cities,
    get_listing_channel_ids,
    get_listing_mids,
    get_listing_photos,
    get_listing_post_targets,
    get_root_categories,
    get_seller_listings,
    get_subcategories,
    has_full_consent,
    is_user_blocked,
    log_action,
    replace_listing_photos,
    send_listing_to_moderation,
    set_user_consent,
    update_listing_field,
    upsert_user,
)
from utils import audit, miniapp, notify
from utils.common import fmt_price, photo_display_url, photo_token, published_photo_urls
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

# Метка сборки страницы. Меняется при заметных правках фронтенда и попадает
# в адреса CSS/JS как `?v=...`, чтобы MAX не показывал старые файлы из кеша,
# а также отдаётся на /api/miniapp/build — по ней видно, какой код реально живёт.
BUILD = "2026-10-28-d"


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda obj: __import__("json").dumps(obj, ensure_ascii=False))


def _error(message: str, status: int = 400, code: str = "invalid") -> web.Response:
    return _json({"error": code, "message": message}, status=status)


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
        if photos:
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
    """Отдаёт страницу мини-приложения (тот же домен, что и API)."""
    index = MINIAPP_DIR / "index.html"
    if not index.exists():
        return web.Response(status=404, text="miniapp not built")
    return web.FileResponse(index, headers={"Cache-Control": "no-store"})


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
    cities = [
        {"id": ch["channel_id"], "title": ch["title"], "city": ch["city"]}
        for ch in get_active_channels()
        if ch["is_active"] and not ch["is_paused"]
    ]
    return _json({
        "cities": cities,
        "categories": _category_tree(),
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
        # Та же логика, что у кнопки «Похожие объявления» в боте: канал объявления
        # плюс его категория, само объявление из подборки исключаем
        source = get_listing(similar_to)
        if not source:
            return _error("Объявление не найдено.", status=404, code="not_found")
        channel_ids = get_listing_channel_ids(similar_to)
        if channel_ids:
            rows = search_listings_in_channel(
                channel_ids[0], source.get("category_id"), limit=CATALOG_PAGE,
            )
        else:
            rows = search_listings_across_channels(
                source.get("category_id"), limit=CATALOG_PAGE,
            )
        rows = [row for row in rows if row["listing_id"] != similar_to]
        category = get_category(source.get("category_id")) or {}
        header = {"title": "Похожие объявления", "subtitle": category.get("name") or ""}
    else:
        channels = [
            ch for ch in get_active_channels() if ch["is_active"] and not ch["is_paused"]
        ]
        if city_title:
            channels = [ch for ch in channels if ch["city"] == city_title]

        # Категория-раздел: показываем и сам узел, и всё вложенное — как «всё в разделе»
        # в боте, иначе выбрав «Одежда» человек не увидит «Женское» и «Детское»
        category_ids = None
        if category_id:
            from models import get_category_descendants

            category_ids = get_category_descendants(category_id) or [category_id]

        if channels and city_title:
            rows = search_listings_in_channel(
                channels[0]["channel_id"], None if category_ids else category_id,
                words or None, exclude or None,
                limit=CATALOG_PAGE, category_ids=category_ids,
            )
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
async def handle_my(request: web.Request) -> web.Response:
    info = _auth(request)
    _remember_user(info["user_id"])
    rows = [row for row in get_seller_listings(info["user_id"]) if row["status"] != "deleted"]
    listing_ids = [row["listing_id"] for row in rows]
    cities_map = get_listing_cities(listing_ids)
    # Ссылки на фото временные — берём свежие у MAX, как и в каталоге
    photo_map = await _fresh_photo_urls(request.app.get("max_api"), listing_ids)
    items = []
    for row in rows:
        urls = photo_map.get(row["listing_id"], [])
        items.append({
            "id": row["listing_id"],
            "title": row["title"],
            "price_text": fmt_price(row.get("price")),
            "status": row["status"],
            "status_text": STATUS_TEXT.get(row["status"], row["status"]),
            "cities": cities_map.get(row["listing_id"], []),
            "photo": next((url for url in urls if url), None),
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
            "category_id": listing.get("category_id"),
            "category": _category_path_text(listing.get("category_id")),
            "status": listing["status"],
            "status_text": STATUS_TEXT.get(listing["status"], listing["status"]),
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
    price, price_error = parse_price(body.get("price"))
    if price_error:
        return _error(price_error)
    description, _note = valid_description(body.get("description"))
    contact, contact_error = valid_contact(body.get("contact"))
    if contact_error:
        return _error(contact_error)
    category_id = _int(body.get("category_id")) or listing.get("category_id")
    if not category_id or not get_category(category_id):
        return _error("Выберите категорию.")

    update_listing_field(listing_id, "title", title)
    update_listing_field(listing_id, "price", price)
    update_listing_field(listing_id, "description", description)
    update_listing_field(listing_id, "contact_info", contact)
    update_listing_field(listing_id, "category_id", category_id)

    photos = body.get("photos")
    if isinstance(photos, list):
        payloads = [p for p in photos if isinstance(p, dict) and p.get("token")]
        if len(payloads) > MAX_PHOTOS:
            return _error(f"Фото может быть не больше {MAX_PHOTOS}.")
        replace_listing_photos(listing_id, payloads)

    was_published = bool(get_listing_post_targets(listing_id))
    try:
        from handlers.seller import _hide_channel_posts, _notify_moderators_about_edit

        api = request.app.get("max_api")
        if api is not None:
            await _hide_channel_posts(api, listing_id)
            if was_published:
                send_listing_to_moderation(listing_id)
            await _notify_moderators_about_edit(api, listing_id, title)
    except Exception:
        logger.exception("Не удалось отправить правку %s на повторную модерацию", listing_id)

    log_action(user_id, audit.ACTION_LISTING_EDIT, "listing", listing_id,
                     details="мини-приложение")
    return _json({"ok": True, "listing_id": listing_id, "remoderated": was_published})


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
    """Отметки согласия из мини-приложения (те же две галочки, что в боте)."""
    info = _auth(request)
    _remember_user(info["user_id"])
    body = await request.json()
    kind = (body.get("kind") or "").strip()
    if kind not in ("pd", "offer"):
        return _error("Неизвестный тип согласия.")
    accepted = bool(body.get("accepted"))
    if accepted:
        set_user_consent(info["user_id"], kind, LEGAL_VERSION)
    else:
        from models import clear_user_consent

        clear_user_consent(info["user_id"], kind)
    return _json({
        "kind": kind,
        "accepted": accepted,
        "consent": has_full_consent(info["user_id"], LEGAL_VERSION),
    })


@api_view
async def handle_submit(request: web.Request) -> web.Response:
    info = _auth(request)
    user_id = info["user_id"]
    _remember_user(user_id)

    if not miniapp.claim_query(info.get("query_id") or ""):
        return _error("Объявление уже отправлено — не нужно нажимать ещё раз.",
                      status=409, code="duplicate")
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
    channel_ids = [int(cid) for cid in channel_ids[:MAX_CITIES_PER_LISTING]]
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
    price, price_error = parse_price(body.get("price"))
    if price_error:
        return _error(price_error)
    description, _note = valid_description(body.get("description"))
    contact, contact_error = valid_contact(body.get("contact"))
    if contact_error:
        return _error(contact_error)

    photos = body.get("photos") or []
    if not isinstance(photos, list) or len(photos) > MAX_PHOTOS:
        return _error(f"Фото может быть не больше {MAX_PHOTOS}.")
    photo_payloads = [p for p in photos if isinstance(p, dict) and p.get("token")]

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
        return _error("Не удалось сохранить объявление. Попробуйте ещё раз.", status=500,
                      code="save")
    for channel_id in channel_ids:
        attach_listing_to_channel(listing_id, channel_id)
    for index, payload in enumerate(photo_payloads):
        add_listing_photo(listing_id, payload, index)

    log_action(user_id, audit.ACTION_LISTING_CREATED, "listing", listing_id,
                     details="мини-приложение")
    await _notify_staff(request, listing_id, title, price, channel_ids)
    logger.info("Мини-приложение: объявление %s создано пользователем %s", listing_id, user_id)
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
