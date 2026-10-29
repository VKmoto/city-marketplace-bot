"""Хранилище состояний FSM для сценариев MAX-бота.

Основное хранилище — Redis: ключ `fsm:{user_id}` → hash `{state, data, msg_id}`,
TTL — час бездействия.

Если Redis недоступен (или `REDIS_URL` пуст), состояния автоматически хранятся
в памяти процесса: бот продолжает работать. Ограничения резервного режима:
состояния не переживают перезапуск и не разделяются между репликами — для одного
контейнера этого достаточно.
"""
import json
import logging
import threading
import time
from typing import Any, Optional

import redis

from config import REDIS_URL
from utils import redis_guard

logger = logging.getLogger("bot.fsm")
_client: Optional[redis.Redis] = None
FSM_TTL = 3600

# Резервное хранилище: {ключ: {"data": {...}, "expires": момент истечения}}
_memory: dict[str, dict[str, Any]] = {}
_memory_lock = threading.Lock()


def get_client() -> redis.Redis:
    global _client
    if _client is None:
        # Таймауты короткие: если Redis не отвечает, бот не должен ждать его в
        # каждом апдейте — через две секунды redis_guard переключит на память.
        _client = redis.from_url(
            REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    return _client


def storage_status() -> str:
    """Чем реально пользуемся — печатается в лог при старте."""
    return redis_guard.status(lambda: get_client().ping())


def reset_memory() -> None:
    """Очищает резервное хранилище и предохранитель (используется в тестах)."""
    with _memory_lock:
        _memory.clear()
    _restored_from_db.clear()
    redis_guard.reset()


class S:
    """Все возможные состояния FSM."""
    IDLE = "idle"
    # Продавец
    SELLER_CITY = "seller_city"
    SELLER_CATEGORY = "seller_category"
    SELLER_SUBCATEGORY = "seller_subcategory"
    SELLER_TITLE = "seller_title"
    SELLER_PRICE = "seller_price"
    SELLER_DESCRIPTION = "seller_description"
    SELLER_CONTACT = "seller_contact"
    SELLER_PHOTOS = "seller_photos"
    SELLER_PREVIEW = "seller_preview"
    # Правка уже поданного объявления
    SELLER_EDIT_TITLE = "seller_edit_title"
    SELLER_EDIT_PRICE = "seller_edit_price"
    SELLER_EDIT_DESCRIPTION = "seller_edit_description"
    SELLER_EDIT_CONTACT = "seller_edit_contact"
    # Покупатель
    BUYER_CITY = "buyer_city"
    BUYER_CATEGORY = "buyer_category"
    BUYER_SUBCATEGORY = "buyer_subcategory"
    BUYER_LIST = "buyer_list"
    BUYER_SEARCH = "buyer_search"
    # Админ/модератор
    ADMIN_CAT_ADD = "admin_cat_add"
    ADMIN_CAT_RENAME = "admin_cat_rename"
    ADMIN_CH_ADD_ID = "admin_ch_add_id"
    ADMIN_CH_ADD_CITY = "admin_ch_add_city"
    ADMIN_CH_RENAME = "admin_ch_rename"
    ADMIN_CH_HEADER = "admin_ch_header"
    ADMIN_CH_OWNER = "admin_ch_owner"
    ADMIN_MOD_ADD_ID = "admin_mod_add_id"
    ADMIN_USER_INPUT = "admin_user_input"
    ADMIN_REJECT_REASON = "admin_reject_reason"
    MOD_PAUSE_REASON = "mod_pause_reason"
    MOD_CH_RENAME = "mod_ch_rename"
    MOD_REJECT_REASON = "mod_reject_reason"
    MOD_TEAM_ADD = "mod_team_add"
    MOD_PLACE_PRICE = "mod_place_price"
    ADMIN_PAYOUT_PERCENT = "admin_payout_percent"


# ==================== Резервное хранилище в памяти ====================

def _mem_read_locked(key: str) -> dict[str, str]:
    """Данные ключа, если он не истёк. Вызывать под замком."""
    item = _memory.get(key)
    if item is None:
        return {}
    if item["expires"] < time.time():
        _memory.pop(key, None)
        return {}
    return dict(item["data"])


def _mem_read(key: str) -> dict[str, str]:
    with _memory_lock:
        return _mem_read_locked(key)


def _mem_write(key: str, updates: dict[str, str]) -> None:
    with _memory_lock:
        data = _mem_read_locked(key)
        data.update(updates)
        _memory[key] = {"data": data, "expires": time.time() + FSM_TTL}


def _mem_delete(key: str) -> None:
    with _memory_lock:
        _memory.pop(key, None)


# ==================== Разбор и сериализация ====================

def _parse(data: dict) -> tuple[str, dict, Optional[str]]:
    """Приводит hash/словарь к (state, data, msg_id)."""
    if not data:
        return S.IDLE, {}, None
    state = data.get("state", S.IDLE)
    try:
        payload = json.loads(data.get("data", "{}"))
    except Exception:
        payload = {}
    raw_mid = data.get("msg_id")
    return state, payload, (str(raw_mid) if raw_mid else None)


def _merge_json(current: Optional[str], kwargs: dict) -> str:
    try:
        data = json.loads(current) if current else {}
    except Exception:
        data = {}
    data.update(kwargs)
    return json.dumps(data, ensure_ascii=False)


def _redis_set_state(key: str, state: str, msg_id: Optional[str], kwargs: dict) -> None:
    c = get_client()
    pipe = c.pipeline()
    pipe.hset(key, "state", state)
    current = c.hget(key, "data")
    pipe.hset(key, "data", _merge_json(current, kwargs))
    if msg_id is not None:
        pipe.hset(key, "msg_id", str(msg_id))
    pipe.expire(key, FSM_TTL)
    pipe.execute()


# ==================== Публичный API ====================

_restored_from_db: set[int] = set()


def last_known_msg_id(user_id: int) -> Optional[str]:
    """Последний известный mid экрана: из состояния, иначе из базы.

    Нужен, когда состояние сценария не восстановилось (перезапуск, чистка Redis):
    без него `render` нечего удалить, и в чате остаются два экрана.
    """
    try:
        _, _, mid = get_state(user_id)
        return str(mid) if mid else _db_msg_id(user_id)
    except Exception:
        return _db_msg_id(user_id)


def _db_msg_id(user_id: int) -> Optional[str]:
    """Последний известный mid экрана из базы (переживает перезапуск).

    Нужен, когда Redis недоступен и состояние живёт в памяти: после деплоя бот иначе
    не находил свой экран и присылал новое меню — в чате появлялись дубли.
    """
    try:
        from models import get_user_last_msg

        return get_user_last_msg(user_id) or None
    except Exception:
        return None


def get_state(user_id: int) -> tuple[str, dict, Optional[str]]:
    """Возвращает (state, data, msg_id). msg_id — строка Message.body.mid из MAX API."""
    key = f"fsm:{user_id}"
    if redis_guard.ready():
        try:
            state, data, mid = _parse(get_client().hgetall(key))
            return state, data, mid or _restore_mid(key, user_id)
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    state, data, mid = _parse(_mem_read(key))
    return state, data, mid or _restore_mid(key, user_id)


def _restore_mid(key: str, user_id: int) -> Optional[str]:
    """Один раз за сессию подтягивает mid из базы, чтобы не плодить новые экраны."""
    if user_id in _restored_from_db:
        return None
    _restored_from_db.add(user_id)
    mid = _db_msg_id(user_id)
    if not mid:
        return None
    if redis_guard.ready():
        try:
            c = get_client()
            c.hset(key, "msg_id", mid)
            c.expire(key, FSM_TTL)
            return mid
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    _mem_write(key, {"msg_id": mid})
    return mid


def set_state(user_id: int, state: str, msg_id: Optional[str] = None, **kwargs) -> None:
    """Устанавливает состояние и обновляет data (merge)."""
    key = f"fsm:{user_id}"
    if redis_guard.ready():
        try:
            _redis_set_state(key, state, msg_id, kwargs)
            return
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    updates = {"state": state, "data": _merge_json(_mem_read(key).get("data"), kwargs)}
    if msg_id is not None:
        updates["msg_id"] = str(msg_id)
    _mem_write(key, updates)


def update_data(user_id: int, **kwargs) -> None:
    """Обновляет data без смены состояния."""
    key = f"fsm:{user_id}"
    if redis_guard.ready():
        try:
            c = get_client()
            c.hset(key, "data", _merge_json(c.hget(key, "data"), kwargs))
            c.expire(key, FSM_TTL)
            return
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    _mem_write(key, {"data": _merge_json(_mem_read(key).get("data"), kwargs)})


def set_msg_id(user_id: int, msg_id) -> None:
    """Запоминает id сообщения бота, которое потом редактируется.

    Дублируем в базу: после перезапуска приложения (Redis на Amvera недоступен)
    состояние в памяти теряется, и без этого бот присылал новое меню вместо правки.
    """
    key = f"fsm:{user_id}"
    try:
        from models import set_user_last_msg

        set_user_last_msg(user_id, str(msg_id))
    except Exception:
        pass
    if redis_guard.ready():
        try:
            c = get_client()
            c.hset(key, "msg_id", str(msg_id))
            c.expire(key, FSM_TTL)
            return
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    _mem_write(key, {"msg_id": str(msg_id)})


def clear_msg_id(user_id: int) -> None:
    """Забывает mid живого экрана (сообщение удалено или закрыто кнопкой «ОК»)."""
    key = f"fsm:{user_id}"
    if redis_guard.ready():
        try:
            get_client().hdel(key, "msg_id")
            return
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    with _memory_lock:
        item = _memory.get(key)
        if item:
            item["data"].pop("msg_id", None)


# Сервисные (эфемерные) сообщения храним ОТДЕЛЬНО от состояния сценария: ключ
# `svc:{user_id}` не трогает `clear()`. Раньше id лежали в данных FSM, и любой
# сброс состояния («Начать», возврат в меню, отмена) их терял — плашки оставались
# в чате навсегда, хотя должны исчезать при следующем действии.
_SERVICE_LIMIT = 50


def _service_key(user_id: int) -> str:
    return f"svc:{user_id}"


def _remember_service_msg_in_db(user_id: int, value: str) -> None:
    """Дублирует плашку в базу: Redis может быть недоступен, память — потеряться."""
    try:
        from utils import db_guard

        if not db_guard.db_ready():
            return
        from models import add_service_message

        add_service_message(user_id, value)
    except Exception:
        logger.debug("Не удалось сохранить плашку в базе", exc_info=True)


def _load_service_msgs_from_db(user_id: int) -> list[str]:
    try:
        from utils import db_guard

        if not db_guard.db_ready():
            return []
        from models import pop_service_messages

        return pop_service_messages(user_id)
    except Exception:
        logger.debug("Не удалось прочитать плашки из базы", exc_info=True)
        return []


def add_service_msg(user_id: int, msg_id) -> None:
    """Запоминает id сервисного сообщения — его удалим при следующем действии.

    Пишем в два места: Redis/память быстро, база — надёжно. Без базы плашки
    оставались в чате навсегда после перезапуска контейнера (деплоя): список id
    лежал в памяти, а Redis на Amvera часто недоступен.
    """
    if not msg_id:
        return
    key = _service_key(user_id)
    value = str(msg_id)
    _remember_service_msg_in_db(user_id, value)
    if redis_guard.ready():
        try:
            client = get_client()
            client.rpush(key, value)
            client.ltrim(key, -_SERVICE_LIMIT, -1)
            return
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    with _memory_lock:
        ids = _memory.setdefault(key, {}).setdefault("service_ids", [])
        ids.append(value)
        del ids[:-_SERVICE_LIMIT]


def pop_service_msgs(user_id: int) -> list[str]:
    """Возвращает и очищает список сервисных сообщений пользователя.

    Складываем оба источника (Redis/память и база) и убираем дубликаты: плашка,
    записанная в оба места, должна удаляться один раз.
    """
    key = _service_key(user_id)
    ids: list[str] = []
    if redis_guard.ready():
        try:
            client = get_client()
            ids = [str(x) for x in client.lrange(key, 0, -1) or []]
            client.delete(key)
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    else:
        with _memory_lock:
            data = _memory.pop(key, {}) or {}
        ids = [str(x) for x in (data.get("service_ids") or [])]

    ids.extend(_load_service_msgs_from_db(user_id))

    unique: list[str] = []
    for item in ids:
        if item not in unique:
            unique.append(item)
    return unique


# Данные, которые переживают сброс состояния: канал, из которого пришёл человек,
# нужен кнопке «Вернуться в канал» в главном меню после любых перезапусков сценария.
_KEEP_ON_CLEAR = {"from_channel_id"}


def clear(user_id: int) -> None:
    """Сбрасывает состояние пользователя, сохраняя «откуда пришёл»."""
    key = f"fsm:{user_id}"
    _restored_from_db.discard(user_id)
    saved: dict = {}
    try:
        state, data, _ = _parse(_mem_read(key)) if not redis_guard.ready() else _parse(
            get_client().hgetall(key)
        )
        saved = {k: v for k, v in (data or {}).items() if k in _KEEP_ON_CLEAR}
    except Exception:
        saved = {}
    if redis_guard.ready():
        try:
            get_client().delete(key)
        except (redis.RedisError, OSError) as exc:
            redis_guard.mark_broken(exc)
    _mem_delete(key)
    if saved:
        update_data(user_id, **saved)
