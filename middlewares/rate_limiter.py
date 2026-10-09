"""Rate limiter на Redis (sliding window). Защищает от флуда callback-запросов."""
import time
import logging
import uuid
import redis
from config import REDIS_URL

logger = logging.getLogger("bot.ratelimit")
_redis_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(REDIS_URL, decode_responses=True)
    return _redis_client


def is_rate_limited(user_id: int, action: str, max_requests: int = 10, window_seconds: int = 30) -> bool:
    """
    Возвращает True, если пользователь превысил лимит.
    action — например, 'callback', 'search', 'send_message'.
    """
    key = f"rl:{action}:{user_id}"
    now = time.time()
    try:
        client = get_redis()
        pipe = client.pipeline()
        pipe.zremrangebyscore(key, 0, now - window_seconds)
        pipe.zcard(key)
        # Член множества должен быть уникальным: time.time() на Windows имеет
        # разрешение ~15.6 мс, поэтому несколько запросов подряд дают одну и ту же
        # строку, ZADD перезаписывает запись и лимит никогда не срабатывает.
        pipe.zadd(key, {f"{now}:{uuid.uuid4().hex}": now})
        pipe.expire(key, window_seconds)
        _, count, _, _ = pipe.execute()
        return int(count) >= max_requests
    except (redis.RedisError, OSError) as e:
        logger.error("Redis error in rate limiter: %s", e)
        # Fail-open: если Redis недоступен, не блокируем пользователей
        return False