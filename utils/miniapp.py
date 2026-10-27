"""Мини-приложение MAX: проверка подписи `initData` и защита от повторов.

MAX передаёт данные пользователя со подписью (HMAC по токену бота). Без этой
проверки любой мог бы подставить чужой `user_id` в запрос и подать объявление от
чужого имени — поэтому все запросы `/api/miniapp/*` требуют валидную подпись.

Алгоритм — из документации MAX:
https://dev.max.ru/docs/webapps/validation
"""
import hashlib
import hmac
import json
import logging
import time
from typing import Optional
from urllib.parse import unquote

logger = logging.getLogger("bot.miniapp")

# Подпись старше часа считается просроченной: столько рекомендуем MAX.
INIT_DATA_MAX_AGE = 60 * 60

# Одно нажатие «Отправить» — одна отправка. `query_id` живёт в пределах сессии,
# повтор того же значения означает повторную отправку формы.
_QUERY_TTL = 10 * 60
_seen_queries: dict[str, float] = {}


class MiniAppAuthError(Exception):
    """Подпись отсутствует, подделана или просрочена."""


def _hmac_sha256(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, hashlib.sha256).digest()


def _parse_pairs(raw: str) -> list[tuple[str, str]]:
    """Разбирает `key=value&...` в пары, декодируя значения."""
    pairs: list[tuple[str, str]] = []
    for chunk in raw.split("&"):
        if not chunk:
            continue
        key, _, value = chunk.partition("=")
        pairs.append((key, unquote(value)))
    return pairs


def validate_init_data(
    init_data: Optional[str],
    bot_token: str,
    *,
    max_age: int = INIT_DATA_MAX_AGE,
    now: Optional[float] = None,
) -> dict:
    """Проверяет подпись и возвращает данные пользователя.

    Возвращает `{"user_id", "chat_id", "chat_type", "query_id", "start_param",
    "auth_date"}`. Бросает `MiniAppAuthError`, если данные нельзя доверять.
    """
    if not init_data:
        raise MiniAppAuthError("нет данных запуска")
    pairs = _parse_pairs(init_data)

    hashes = [value for key, value in pairs if key == "hash"]
    if len(hashes) != 1:
        raise MiniAppAuthError("подпись отсутствует или продублирована")
    provided = hashes[0]

    launch_params = "\n".join(
        f"{key}={value}" for key, value in sorted(pairs) if key != "hash"
    )
    secret = _hmac_sha256(b"WebAppData", (bot_token or "").encode("utf-8"))
    expected = _hmac_sha256(secret, launch_params.encode("utf-8")).hex()
    if not hmac.compare_digest(expected, provided):
        raise MiniAppAuthError("подпись не совпала")

    fields = {key: value for key, value in pairs if key != "hash"}

    timestamp = fields.get("auth_date")
    try:
        auth_date = int(timestamp) if timestamp else 0
    except (TypeError, ValueError):
        raise MiniAppAuthError("некорректная дата выдачи данных") from None
    current = time.time() if now is None else now
    if auth_date <= 0 or current - auth_date > max_age:
        raise MiniAppAuthError("данные запуска устарели")
    if auth_date - current > 300:
        raise MiniAppAuthError("дата выдачи данных из будущего")

    user_id = None
    raw_user = fields.get("user")
    if raw_user:
        try:
            user_id = int(json.loads(raw_user).get("id"))
        except (ValueError, TypeError, json.JSONDecodeError):
            raise MiniAppAuthError("не удалось прочитать пользователя") from None
    if not user_id:
        raise MiniAppAuthError("в данных запуска нет пользователя")

    chat_id = None
    chat_type = None
    raw_chat = fields.get("chat")
    if raw_chat:
        try:
            chat = json.loads(raw_chat)
            chat_id = int(chat.get("id")) if chat.get("id") is not None else None
            chat_type = chat.get("type")
        except (ValueError, TypeError, json.JSONDecodeError):
            chat_id, chat_type = None, None

    return {
        "user_id": user_id,
        "chat_id": chat_id,
        "chat_type": chat_type,
        "query_id": fields.get("query_id") or "",
        "start_param": fields.get("start_param") or "",
        "auth_date": auth_date,
    }


def claim_query(query_id: str, ttl: int = _QUERY_TTL) -> bool:
    """Отмечает `query_id` использованным: False — значит уже было.

    Нужно, чтобы двойной тап по «Отправить» не создавал два объявления.
    """
    if not query_id:
        return True
    now = time.monotonic()
    for key, stamp in list(_seen_queries.items()):
        if now - stamp > ttl:
            _seen_queries.pop(key, None)
    if query_id in _seen_queries:
        return False
    _seen_queries[query_id] = now
    return True


def reset_queries() -> None:
    """Сбрасывает историю отправок (для тестов)."""
    _seen_queries.clear()
