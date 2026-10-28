"""Общие хелперы для обработчиков: извлечение message_id, форматирование, отправка/редактирование.

В MAX Bot API идентификатор сообщения — это строка Message.body.mid
(поля message_id у объекта Message нет).
"""
import logging
import re
from decimal import Decimal
from html import escape
from typing import Optional

from max_api import MaxAPI
from utils import fsm

logger = logging.getLogger("bot.common")


def extract_message_id(resp) -> Optional[str]:
    """Достаёт mid из ответа API: {'message': {'body': {'mid': ...}}} и фолбэки."""
    if not isinstance(resp, dict):
        return None
    msg = resp.get("message")
    if isinstance(msg, dict):
        body = msg.get("body")
        if isinstance(body, dict) and body.get("mid"):
            return str(body["mid"])
        if msg.get("mid"):
            return str(msg["mid"])
        if msg.get("message_id"):
            return str(msg["message_id"])
    if resp.get("mid"):
        return str(resp["mid"])
    return None


def photo_token(payload) -> Optional[dict]:
    """Достаёт из payload фото то, что API примет при отправке: token или url.

    MAX присылает изображение во вложении с разной структурой (плоский token,
    вложенный photos.photoId.token и т.п.). При отправке нужен только token/url,
    иначе API отклоняет вложение — так объявление оставалось без фото.
    """
    if not isinstance(payload, dict):
        return None
    token = payload.get("token")
    if isinstance(token, str) and token:
        return {"token": token}
    photos = payload.get("photos")
    if isinstance(photos, dict):
        for value in photos.values():
            inner = value.get("token") if isinstance(value, dict) else None
            if isinstance(inner, str) and inner:
                return {"token": inner}
    url = payload.get("url")
    if isinstance(url, str) and url.startswith("http"):
        return {"url": url}
    return None


def _is_display_url(url) -> bool:
    """Похоже ли на ссылку самой картинки, а не на адрес загрузки.

    При загрузке через `/uploads?type=image` MAX возвращает адрес приёмника
    (`.../upload...`), открывать его в браузере бессмысленно — получится битая
    картинка. Настоящая ссылка приходит только в отправленном сообщении.
    """
    if not isinstance(url, str) or not url.startswith("http"):
        return False
    lowered = url.lower()
    return "/upload" not in lowered and "upload." not in lowered


_IMAGE_URL_KEYS = ("url", "src", "photo_url", "photoUrl", "link")


def _deep_image_url(node, depth: int = 0) -> Optional[str]:
    """Первый http-адрес картинки на любой глубине payload.

    Зачем: у фото, загруженных через `/uploads`, MAX раскладывает ответ по-своему,
    и известных мест (`url`, `photos.*.url`, `files[]`) не хватает — в каталоге
    оставалась заглушка, хотя в канале картинка есть. Обход по всем уровням находит
    ссылку, где бы она ни лежала.
    """
    if depth > 6:
        return None
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _IMAGE_URL_KEYS and _is_display_url(value):
                return value
        for value in node.values():
            found = _deep_image_url(value, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _deep_image_url(item, depth + 1)
            if found:
                return found
    return None


def photo_display_url(payload) -> Optional[str]:
    """Публичная ссылка на изображение — для превью в каталоге мини-приложения.

    MAX отдаёт ссылку по-разному: плоско в `url`, вложенно в `photos.<id>.url`
    или в списке `files[]`. Токен для отправки в браузере не откроется, поэтому
    нужна именно http(s)-ссылка.
    """
    if isinstance(payload, dict):
        url = payload.get("url")
        if _is_display_url(url):
            return url
        photos = payload.get("photos")
        if isinstance(photos, dict):
            for value in photos.values():
                nested = value.get("url") if isinstance(value, dict) else None
                if _is_display_url(nested):
                    return nested
        files = payload.get("files")
        if isinstance(files, list):
            for item in files:
                nested = item.get("url") if isinstance(item, dict) else None
                if _is_display_url(nested):
                    return nested
        # Последний шанс: обходим весь payload, где бы ссылка ни оказалась
        return _deep_image_url(payload)
    return None


def photo_payload_for_storage(payload) -> Optional[dict]:
    """Что сохранить в БД: `token` для отправки плюс `url` для превью.

    Раньше хранили только `{"token": ...}` — API такое принимает, но в каталоге
    мини-приложения нечего показать, и оставалась серая заглушка. Лишняя ссылка
    отправке не мешает: `photos_to_attachments` берёт только token/url.
    """
    stored = photo_token(payload)
    if stored is None:
        return payload if isinstance(payload, dict) and payload else None
    url = photo_display_url(payload)
    if url and "url" not in stored:
        stored["url"] = url
    return stored


def published_photo_urls(resp) -> dict[str, str]:
    """Сопоставление «токен → ссылка» из ответа MAX на отправку сообщения.

    Нужно после публикации поста: только в ответе появляется настоящая ссылка на
    картинку, по которой её можно показать в каталоге мини-приложения.
    """
    result: dict[str, str] = {}
    if not isinstance(resp, dict):
        return result
    message = resp.get("message")
    body = message.get("body") if isinstance(message, dict) else None
    if not isinstance(body, dict):
        body = message if isinstance(message, dict) else None
    if not isinstance(body, dict):
        body = resp.get("body") if isinstance(resp.get("body"), dict) else resp
    for att in body.get("attachments") or []:
        if not isinstance(att, dict) or att.get("type") not in ("image", "photo"):
            continue
        payload = att.get("payload")
        if not isinstance(payload, dict):
            continue
        url = photo_display_url(payload)
        if not url:
            continue
        token = payload.get("token")
        if not isinstance(token, str) or not token:
            photos = payload.get("photos")
            if isinstance(photos, dict):
                for value in photos.values():
                    inner = value.get("token") if isinstance(value, dict) else None
                    if isinstance(inner, str) and inner:
                        token = inner
                        break
        if isinstance(token, str) and token:
            result[token] = url
    return result


def photos_to_attachments(photos: list) -> list[dict]:
    """Вложения изображений. Элементы — готовые payload-словари либо строковые id."""
    result: list[dict] = []
    for p in photos or []:
        if isinstance(p, dict):
            clean = photo_token(p)
            if clean:
                result.append({"type": "image", "payload": clean})
            else:
                result.append({"type": "image", "payload": p})
        else:
            result.append({"type": "image", "payload": {"token": str(p)}})
    return result


_HANDLE_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,64}$")


def safe_username(username: Optional[str]) -> str:
    """Годный для ссылки хендл или пустая строка.

    Ссылка на профиль в MAX строится только из username-хендла. В поле `username`
    иногда приходит отображаемое имя («Владимир Сухомлин») — из него адресуемой
    ссылки нет, и MAX показывает по ней «Информация недоступна». Поэтому берём
    только настоящий хендл, а иначе ссылку не строим вовсе.
    """
    name = (username or "").strip().lstrip("@")
    return name if _HANDLE_RE.match(name) else ""


_MAX_LINK_RE = re.compile(r"https?://(?:web\.)?max\.ru/\S+", re.IGNORECASE)


_PHONE_RE = re.compile(r"\+?\d[\d\s()\-]{5,}\d")


def extract_phone(contact_info: Optional[str]) -> str:
    """Первый телефон из контакта в виде tel:+7XXXXXXXXXX (для кнопки «Позвонить»).

    Контакт может содержать несколько номеров и любой текст: берём первый номер,
    который вообще похож на телефон. Если строкой с разделителями не нашли —
    пробуем вытащить просто последовательность цифр.
    """
    text = contact_info or ""
    match = _PHONE_RE.search(text)
    digits = re.sub(r"\D", "", match.group(0)) if match else ""
    if len(digits) < 10:
        # запасной путь: в тексте могут быть нестандартные разделители
        for chunks in re.findall(r"[+\d][\d\s\-().]{8,}", text):
            candidate = re.sub(r"\D", "", chunks)
            if len(candidate) >= 10:
                digits = candidate
                break
    if len(digits) < 10:
        return ""
    if len(digits) == 11 and digits[0] in "78":
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    elif len(digits) > 11:
        digits = digits[-11:]
    return "tel:+" + digits


def phone_text(contact_info: Optional[str]) -> str:
    """Человекочитаемый вид телефона из tel:-строки."""
    tel = extract_phone(contact_info)
    return tel.replace("tel:", "") if tel else ""


def phone_list(contact_info: Optional[str]) -> list[str]:
    """Все телефоны из контакта в виде +7XXXXXXXXXX (MAX сам делает их кликабельными)."""
    text = contact_info or ""
    result: list[str] = []
    for chunk in re.findall(r"\+?\d[\d\s()\-]{5,}\d", text):
        tel = extract_phone(chunk)
        if tel:
            number = tel.replace("tel:", "")
            if number not in result:
                result.append(number)
    if not result:
        single = extract_phone(text)
        if single:
            result.append(single.replace("tel:", ""))
    return result


def extract_profile_link(contact_info: Optional[str]) -> str:
    """Ссылка на профиль MAX из контакта продавца.

    Ника у личных профилей MAX нет: единственная рабочая ссылка — `max.ru/u/<хеш>`,
    которую приложение выдаёт в профиле кнопкой «Поделиться» (или QR-кодом).
    Если продавец вставил её в контакт, её и используем для кнопки «Написать продавцу».
    """
    match = _MAX_LINK_RE.search(contact_info or "")
    return match.group(0).rstrip(".,;)") if match else ""


def seller_profile_link(username: Optional[str]) -> str:
    """Ссылка на личный чат с человеком в MAX (если известен его @username).

    Переписку покупателя и продавца лучше вести напрямую: бот не может удалять
    сообщения пользователя, и через него в чате копились бы огромные истории.
    """
    name = safe_username(username)
    return f"https://max.ru/{name}" if name else ""


def bot_deep_link(bot_username: str, payload: str = "") -> str:
    """Ссылка в бота с параметром запуска: https://max.ru/<bot>?start=<payload>."""
    name = safe_username(bot_username)
    if not name:
        return ""
    base = f"https://max.ru/{name}"
    return f"{base}?start={payload}" if payload else base


def mini_app_link(bot_username: str, payload: str = "") -> str:
    """Ссылка на мини-приложение бота: https://max.ru/<bot>?startapp=<payload>.

    `startapp` открывает мини-приложение (а не чат), `payload` попадает в
    `WebApp.initDataUnsafe.start_param`. Допустимые символы — латиница, цифры,
    `_` и `-`, поэтому параметры кодируем словами: `create`, `similar_12`.
    """
    name = safe_username(bot_username)
    if not name:
        return ""
    base = f"https://max.ru/{name}"
    return f"{base}?startapp={payload}" if payload else f"{base}?startapp"


def fmt_price(price) -> str:
    """Цена для показа: «2 500 ₽». Разряд разделяем пробелом — цифру видно сразу."""
    if price in (0, None):
        return "Бесплатно"
    try:
        if float(price).is_integer():
            return f"{int(price):,} ₽".replace(",", "\u00a0")
        return f"{price} ₽"
    except (TypeError, ValueError):
        return str(price)


def listing_card_text(
    listing: dict, photos_count: int = 0, show_seller_id: bool = False, seller_link: str = ""
) -> str:
    """Единый формат карточки объявления."""
    text = f"📦 {listing['title']}\n💰 {fmt_price(listing.get('price'))}\n"
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}\n"
    if seller_link:
        text += f"💬  {seller_link}\n"
    if show_seller_id:
        text += f"👤  seller_id: {listing['seller_id']}\n"
    if photos_count:
        text += f"📷 Фото: {photos_count}"
    return text.rstrip("\n")


def fmt_money(value, currency: bool = True) -> str:
    """Деньги для показа: «1 200 ₽», «960,50 ₽». Копейки — только когда они есть."""
    try:
        amount = Decimal(str(value or 0))
    except Exception:
        return str(value)
    if amount == amount.to_integral_value():
        text = f"{int(amount):,}".replace(",", "\u00a0")
    else:
        text = f"{amount:.2f}".replace(".", ",")
    return f"{text} ₽" if currency else text


def truncate(s: str, n: int = 35) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def breadcrumb(*parts) -> str:
    """Строка «где я нахожусь» для экранов: «👑 Админ-панель · 📢 Каналы · Название».

    Нужна, чтобы в глубоких экранах было видно, откуда пришли: кнопка «Назад»
    возвращает на уровень выше, а крошки показывают, где этот уровень.
    """
    return " · ".join(str(p).strip() for p in parts if p)


def promo_until_text(listing: dict) -> str:
    """«до 26.10» — до какого числа объявление поднято (пусто, если срока нет).

    Показываем дату, а не «3 дн.»: пост в канале живёт днями, число дней в нём
    устаревает уже на следующее утро, а дата остаётся верной до перерисовки поста
    при истечении срока.
    """
    until = listing.get("promoted_until")
    if not hasattr(until, "strftime"):
        return ""
    try:
        from utils import timefmt

        stamp = timefmt.fmt(until, "%d.%m")
    except Exception:
        logger.debug("Не удалось отформатировать срок продвижения %s", listing.get("listing_id"))
        return ""
    return f"до {stamp}" if stamp else ""


def promo_badge_html(listing: dict) -> str:
    """Ярлык статуса для платного поста: «🔥 ПОДНЯТО · до 26.10».

    Красным помечается только сам статус: красный заголовок во всю ширину читался
    как ошибка (тем же красным бот пишет предупреждения), а маленькая метка
    воспринимается как ярлык «выделено». Размер акцента делает `<h1>`, а полужирный
    держит ярлык на фоне фотографий и текста.
    """
    tail = promo_until_text(listing)
    return f"<mark><b>🔥 ПОДНЯТО</b></mark>" + (f" · {tail}" if tail else "")


def promo_status_line(listing: dict) -> str:
    """Строка статуса для экранов: «🔥 Поднято в каталоге до 26.10»."""
    tail = promo_until_text(listing)
    return "🔥 Поднято в каталоге" + (f" {tail}" if tail else "")


# Красная линия-рамка вокруг платного поста. Горизонтальная черта `─` в моноширинном
# шрифте идёт сплошной линией по середине строки — подчёркивания лежат внизу и
# выглядят как подчёркнутый текст, поэтому от них отказались. `<mark>` — единственный
# способ сделать линию красной: других цветов в MAX нет. Полужирный — просьба
# владельца; если `<code>` перебивает вес, черта просто останется обычной.
PROMO_RULE_WIDTH = 20
PROMO_RULE = (
    "<mark><b><code>" + "\u2500" * PROMO_RULE_WIDTH + "</code></b></mark>"
)


def listing_post(listing: dict) -> tuple[str, Optional[str]]:
    """Текст поста и разметка для MAX.

    Платное объявление (is_promoted) выделяем: ярлык-статус красным (`<mark>`) и
    заголовок крупным (`<h1>`) — размер цепляет взгляд сильнее цвета, а цена уходит
    в моноширинный «ценник». Позицию в канале менять нельзя — новые посты и так внизу,
    а закреп один и занят шапкой, поэтому выделение это единственный видимый акцент.
    """
    if listing.get("is_promoted"):
        return listing_post_html(listing), "html"
    return listing_post_text(listing), None


def listing_post_html(listing: dict) -> str:
    """Размеченный текст платного поста. Пользовательский текст экранируем."""
    title = escape(str(listing.get("title") or ""))
    text = f"{PROMO_RULE}\n{promo_badge_html(listing)}\n<h1><b>{title}</b></h1>\n"
    text += f"💰 <code><b>{escape(fmt_price(listing.get('price')))}</b></code>\n"
    if listing.get("description"):
        text += f"📝  {escape(str(listing['description']))}\n"
    text += f"📞  {escape(str(listing.get('contact_info') or ''))}\n{PROMO_RULE}"
    return text


def listing_post_text(listing: dict, seller_link: str = "") -> str:
    """Текст поста объявления в канале — единый формат для публикации и правок.

    Контакты всегда печатаются в тексте: MAX сам делает телефоны кликабельными, а
    кнопку «позвонить» он не принимает (в `link` только http/https).
    """
    text = f"📦 {listing['title']}\n💰 {fmt_price(listing.get('price'))}\n"
    if listing.get("description"):
        text += f"📝  {listing['description']}\n"
    text += f"📞  {listing['contact_info']}"
    if seller_link:
        text += f"\n💬  {seller_link}"
    return text.rstrip("\n")


def _attachments(keyboard: Optional[dict], attachments: Optional[list]) -> list:
    """Вложения экрана. Пустой список означает «кнопок нет» — и это отправляется.

    Важно: MAX сохраняет старую клавиатуру, если не передать attachments вообще.
    Поэтому «нет кнопок» нужно отправлять явным пустым списком, иначе у нового
    текста остаются кнопки предыдущего экрана.
    """
    if attachments is not None:
        return attachments
    return [keyboard] if keyboard else []


async def send_new(
    user_id: int,
    api: MaxAPI,
    text: str,
    keyboard: Optional[dict] = None,
    attachments: Optional[list] = None,
) -> Optional[str]:
    """Отправляет новое сообщение, возвращает его mid (для последующего редактирования)."""
    resp = await api.send_message(
        user_id=user_id, text=text, attachments=_attachments(keyboard, attachments)
    )
    return extract_message_id(resp)


async def edit(
    msg_id: Optional[str], api: MaxAPI, text: str, keyboard: Optional[dict] = None
) -> None:
    """Редактирует сообщение бота по mid. Молча пропускает, если id неизвестен."""
    if msg_id is None:
        return
    await api.update_message(msg_id, text, attachments=_attachments(keyboard, None))


async def replace_screen(
    user_id: int,
    api: MaxAPI,
    text: str,
    keyboard: Optional[dict] = None,
    attachments: Optional[list] = None,
    reset: bool = False,
    old_msg_id: Optional[str] = None,
) -> Optional[str]:
    """Убирает текущий экран и присылает новый.

    Нужно для «входов заново» — кнопка «Начать», вход из канала: прежнее сообщение
    могло быть удалено вместе с перепиской, но `PUT /messages` в этом случае всё
    равно отвечает успехом, и правка уходит «в пустоту» (пользователь не видит
    ничего). Удаление + новое сообщение гарантируют видимый результат, а экран
    всё равно остаётся один.

    `reset=True` дополнительно сбрасывает сценарий (как «Начать»).
    `old_msg_id` — если состояние уже сброшено, старый экран передаётся явно,
    иначе его не удалить и в чате останутся два экрана.

    Порядок важен: **сначала отправляем новый экран и только потом удаляем старый**.
    Если отправка не удалась (MAX ответил ошибкой или 429), старый экран остаётся —
    лучше дубликат, чем пустой чат.
    """
    _, _, live_id = fsm.get_state(user_id)
    old_id = old_msg_id or live_id
    if reset:
        # reset=true сбрасывает состояние, а вместе с ним и список эфемерных плашек —
        # поэтому сначала удаляем их, иначе они остаются в чате навсегда
        try:
            from utils import notify as notify_mod

            await notify_mod.purge_service_messages(api, user_id)
        except Exception:
            logger.debug("Не удалось убрать сервисные сообщения перед сбросом экрана")
        fsm.clear(user_id)

    new_id = await send_new(user_id, api, text, keyboard, attachments)
    if not new_id:
        logger.warning(
            "MAX не вернул mid нового сообщения — старый экран оставляю, "
            "следующий экран уйдёт отдельным сообщением"
        )
        return None
    if old_id and str(old_id) != str(new_id):
        try:
            await api.delete_message(old_id)
        except Exception:
            logger.debug("Старый экран %s уже недоступен", old_id)
    fsm.set_msg_id(user_id, new_id)
    return new_id


async def render(
    user_id: int,
    api: MaxAPI,
    msg_id: Optional[str],
    text: str,
    keyboard: Optional[dict] = None,
    attachments: Optional[list] = None,
) -> Optional[str]:
    """Показывает экран: редактирует сообщение бота, иначе отправляет новое и запоминает его mid.

    Нужно для входа из поста канала: в личке пользователя ещё нет сообщения бота,
    редактировать нечего. Заодно чинит случай устаревшего mid (сообщение удалено) —
    тогда MAX вернёт ошибку и мы отправим новое.

    Если правка не прошла, старый экран **удаляем**: правило «один живой экран» важнее
    сохранения старого сообщения, иначе в чате остаются меню и панель одновременно.
    """
    att = _attachments(keyboard, attachments)
    if not msg_id:
        # Состояние могло не восстановиться после перезапуска: берём последний mid
        # из базы, иначе старый экран не удалить и в чате останутся два
        msg_id = fsm.last_known_msg_id(user_id)
    if msg_id and await api.update_message(msg_id, text, attachments=att):
        # Экран остался тем же сообщением — держим mid в FSM, даже если состояние
        # сценария к этому моменту успели сбросить (например, возврат в меню)
        fsm.set_msg_id(user_id, msg_id)
        return msg_id
    if msg_id:
        # Правка не прошла (сообщение удалено или MAX отказал) — отправляем новое.
        # Пишем об этом, иначе в логе видно только успешную доставку апдейта.
        logger.warning("Не удалось обновить экран %s — отправляю новое сообщение", msg_id)
    new_id = await send_new(user_id, api, text, attachments=att)
    if new_id:
        fsm.set_msg_id(user_id, new_id)
        if msg_id and str(new_id) != str(msg_id):
            # Старый экран мог остаться видимым: удаляем, чтобы не было двух экранов
            try:
                await api.delete_message(msg_id)
            except Exception:
                logger.debug("Старый экран %s удалить не удалось", msg_id)
    return new_id
