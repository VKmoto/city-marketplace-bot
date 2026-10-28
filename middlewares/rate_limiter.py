"""Rate limiter (sliding window). Защищает от флуда callback-запросов.

Считает запросы в Redis. Если Redis недоступен, счётчики ведутся в памяти
процесса: лимит продолжает работать (для одного контейнера этого достаточно),
а в лог пишется одна строка вместо ошибки на каждый запрос.
"""
import logging
import threading
import time
import uuid
from collections import deque

import redis

from config import REDIS_URL
from utils import redis_guard

logger = logging.getLogger("bot.ratelimit")
_redis_client: redis.Redis | None = None

# Резервное хранилище: {ключ: deque(моменты запросов)}
_windows: dict[str, deque] = {}
_windows_lock = threading.Lock()


def get_redis() -> redis.Redis:
    global _redis_client
    if _redis_client is None:
        # Таймаут короткий: недоступный Redis не должен задерживать обработку
        # апдейта — счётчики продолжат работать в памяти процесса.
        _redis_client = redis.from_url(
            REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    return _redis_client


def storage_status() -> str:
    """Чем реально пользуемся — печатается в лог при старте."""
    return redis_guard.status(lambda: get_redis().ping())


def reset_memory() -> None:
    """Очищает счётчики в памяти и предохранитель (используется в тестах)."""
    with _windows_lock:
        _windows.clear()
    redis_guard.reset()


def _memory_is_limited(key: str, now: float, max_requests: int, window_seconds: int) -> bool:
    """Тот же алгоритм, что и в Redis, но на deque в памяти процесса."""
    with _windows_lock:
        window = _windows.setdefault(key, deque())
        while window and window[0] <= now - window_seconds:
            window.popleft()
        if len(window) >= max_requests:
            return True
        window.append(now)
        return False


def is_rate_limited(user_id: int, action: str, max_requests: int = 10, window_seconds: int = 30) -> bool:
    """
    Возвращает True, если пользователь превысил лимит.
    action — например, 'callback', 'search', 'send_message'.
    """
    key = f"rl:{action}:{user_id}"
    now = time.time()

    if redis_guard.ready():
        try:
            client = get_redis()
            # Сначала считаем, и только если лимит не превышен — записываем запрос.
            # Иначе каждая отклонённая попытка сама продлевает окно, и пользователь
            # «залипает» в блокировке, пока не перестанет нажимать.
            client.zremrangebyscore(key, 0, now - window_seconds)
            if int(client.zcard(key)) >= max_requests:
                return True
            # Член множества должен быть уникальным: time.time() на Windows имеет
            # разрешение ~15.6 мс, поэтому несколько запросов подряд дают одну и ту же
            # строку, ZADD перезаписывает запись и лимит никогда не срабатывает.
            client.zadd(key, {f"{now}:{uuid.uuid4().hex}": now})
            client.expire(key, window_seconds)
            return False
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)

    return _memory_is_limited(key, now, max_requests, window_seconds)
