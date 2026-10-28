"""Мини-приложение MAX: проверка подписи `initData` и защита от повторов.

MAX передаёт данные пользователя со подписью (HMAC по токену бота). Без этой
проверки любой мог бы подставить чужой `user_id` в запрос и подать объявление от
чужого имени — поэтому все запросы `/api/miniapp/*` требуют валидную подпись.

Ключи попыток отправки (идемпотентность) живут в Redis, а если он недоступен —
в нашей базе: на Amvera Redis чаще всего не работает, а объявления должны
защищаться от дублей и после перезапуска контейнера. Последний рубеж — память
процесса (работает, но не переживает рестарт).

Алгоритм подписи — из документации MAX:
https://dev.max.ru/docs/webapps/validation
"""
import hashlib
import hmac
import json
import logging
import threading
import time
from typing import Optional
from urllib.parse import unquote

import redis

from config import REDIS_URL
from utils import redis_guard

logger = logging.getLogger("bot.miniapp")

# Подпись старше часа считается просроченной: столько рекомендуем MAX.
INIT_DATA_MAX_AGE = 60 * 60

# Одна попытка отправки — одно объявление. Ключ живёт 10 минут: этого хватает,
# чтобы отсечь двойной тап и повтор после таймаута, и при этом человек не
# «залипает» в блокировке, если решил подать объявление заново.
ATTEMPT_TTL = 10 * 60

_client: Optional[redis.Redis] = None

# Redis оказался недоступен (при старте или по ходу работы) — до перезапуска
# работаем с базой. Дёргать Redis в каждом запросе нельзя: ожидание таймаута
# задерживало бы отправку объявления на секунды.
_use_fallback = False

# Последний рубеж, если и база недоступна: {ключ: (истечение, id объявления)}
_attempts: dict[str, tuple[float, Optional[int]]] = {}
_attempts_lock = threading.Lock()


class MiniAppAuthError(Exception):
    """Подпись отсутствует, подделана или просрочена."""


def get_client() -> redis.Redis:
    """Клиент Redis для ключей попыток (тот же DSN, что у FSM).

    Таймауты короткие: если Redis не отвечает, ждать его в каждом запросе нельзя.
    """
    global _client
    if _client is None:
        _client = redis.from_url(
            REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    return _client


def storage_status() -> str:
    """Чем будут храниться ключи попыток — пишется в лог при старте.

    Это и есть проверка Redis при запуске: если он не ответил, он помечается
    недоступным, и дальше работа идёт с базой до перезапуска приложения.
    """
    global _use_fallback
    if not redis_guard.enabled():
        _use_fallback = True
        return "база данных (REDIS_URL не задан)"
    try:
        get_client().ping()
        return "Redis"
    except (redis.RedisError, OSError) as exc:
        _use_fallback = True
        redis_guard.mark_broken(exc)
        return f"база данных (Redis недоступен: {exc})"


def _redis_usable() -> bool:
    return redis_guard.ready() and not _use_fallback


def _mark_redis_broken(exc: Exception) -> None:
    """Redis перестал отвечать: до перезапуска идём в базу, а не ждём таймаут."""
    global _use_fallback
    _use_fallback = True
    redis_guard.mark_broken(exc)


def _claim_in_db(key: str, ttl: int) -> Optional[tuple[bool, Optional[int]]]:
    """Ключ попытки в базе. `None` — база недоступна, остаётся память."""
    try:
        from models import claim_attempt_key

        return claim_attempt_key(key, ttl)
    except Exception as exc:
        logger.warning("Ключи попыток: база недоступна (%s) — храню в памяти", exc)
        return None


def _remember_in_db(key: str, listing_id: int, ttl: int) -> bool:
    try:
        from models import remember_attempt_key

        remember_attempt_key(key, listing_id, ttl)
        return True
    except Exception as exc:
        logger.warning("Ключи попыток: не удалось записать в базу (%s)", exc)
        return False


def _release_in_db(key: str) -> bool:
    try:
        from models import release_attempt_key

        release_attempt_key(key)
        return True
    except Exception as exc:
        logger.warning("Ключи попыток: не удалось снять метку в базе (%s)", exc)
        return False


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


def claim_attempt(key: str, ttl: int = ATTEMPT_TTL) -> tuple[bool, Optional[int]]:
    """Занимает ключ попытки: `(новая ли попытка, id уже созданного объявления)`.

    Возвращает `(True, None)` — попытку можно создавать; `(False, None)` — такая
    попытка уже в работе (двойной тап); `(False, listing_id)` — объявление по этой
    попытке уже создано и его можно отдать повторно.

    Метку ставим только перед созданием, после всех проверок: иначе любая ошибка
    валидации «съедала» бы попытку, и исправленную форму нельзя было отправить.

    Порядок хранилищ: Redis → база → память. Выбор делается по доступности, а не
    по настройке: на Amvera Redis часто выключен, и тогда ключи живут в базе.
    """
    if _redis_usable():
        try:
            client = get_client()
            # SET NX — атомарно: из двух одновременных запросов ключ получит один.
            if client.set(key, "", nx=True, ex=ttl):
                return True, None
            value = client.get(key) or ""
            return False, int(value) if str(value).isdigit() else None
        except (redis.RedisError, OSError) as exc:
            _mark_redis_broken(exc)

    in_db = _claim_in_db(key, ttl)
    if in_db is not None:
        return in_db

    now = time.time()
    with _attempts_lock:
        _prune_attempts(now)
        item = _attempts.get(key)
        if item is None:
            _attempts[key] = (now + ttl, None)
            return True, None
        return False, item[1]


def remember_attempt(key: str, listing_id: int, ttl: int = ATTEMPT_TTL) -> None:
    """Запоминает, какое объявление создано этой попыткой.

    Нужно, чтобы повтор (после таймаута или двойного тапа) получил тот же
    `listing_id`, а не второе объявление.
    """
    listing_id = int(listing_id)
    if _redis_usable():
        try:
            get_client().set(key, str(listing_id), ex=ttl)
            return
        except (redis.RedisError, OSError) as exc:
            _mark_redis_broken(exc)
    if _remember_in_db(key, listing_id, ttl):
        return
    with _attempts_lock:
        _attempts[key] = (time.time() + ttl, listing_id)


def release_attempt(key: str) -> None:
    """Снимает метку: создание не удалось, повтор должен пройти."""
    if _redis_usable():
        try:
            get_client().delete(key)
            return
        except (redis.RedisError, OSError) as exc:
            _mark_redis_broken(exc)
    if _release_in_db(key):
        return
    with _attempts_lock:
        _attempts.pop(key, None)


def _prune_attempts(now: float) -> None:
    """Убирает истёкшие ключи из памяти. Вызывать под замком."""
    for key, (expires, _listing_id) in list(_attempts.items()):
        if expires < now:
            _attempts.pop(key, None)


def reset_attempts() -> None:
    """Сбрасывает историю попыток и выбор хранилища (для тестов)."""
    global _use_fallback
    with _attempts_lock:
        _attempts.clear()
    _use_fallback = False
    redis_guard.reset()


def _prune_attempts(now: float) -> None:
    """Убирает истёкшие ключи из памяти. Вызывать под замком."""
    for key, (expires, _listing_id) in list(_attempts.items()):
        if expires < now:
            _attempts.pop(key, None)


def reset_attempts() -> None:
    """Сбрасывает историю попыток (для тестов)."""
    with _attempts_lock:
        _attempts.clear()
    redis_guard.reset()
