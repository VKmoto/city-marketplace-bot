"""
Redis-based FSM storage для сценариев MAX-бота.
Ключ: fsm:{user_id} → hash { state, data, msg_id }
TTL: 1 час бездействия.
"""
import json
import logging
from typing import Any, Optional
import redis
from config import REDIS_URL

logger = logging.getLogger("bot.fsm")
_client: Optional[redis.Redis] = None
FSM_TTL = 3600


def get_client() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.from_url(REDIS_URL, decode_responses=True)
    return _client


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
    BUYER_MSG_TO_SELLER = "buyer_msg"
    SELLER_REPLY_TO_BUYER = "seller_reply"
    # Админ/модератор
    ADMIN_CAT_ADD = "admin_cat_add"
    ADMIN_CAT_RENAME = "admin_cat_rename"
    ADMIN_CH_ADD_ID = "admin_ch_add_id"
    ADMIN_CH_ADD_CITY = "admin_ch_add_city"
    ADMIN_CH_RENAME = "admin_ch_rename"
    ADMIN_CH_OWNER = "admin_ch_owner"
    ADMIN_MOD_ADD_ID = "admin_mod_add_id"
    ADMIN_USER_INPUT = "admin_user_input"
    ADMIN_REJECT_REASON = "admin_reject_reason"
    MOD_PAUSE_REASON = "mod_pause_reason"
    MOD_CH_RENAME = "mod_ch_rename"
    MOD_REJECT_REASON = "mod_reject_reason"
    MOD_TEAM_ADD = "mod_team_add"


def get_state(user_id: int) -> tuple[str, dict, Optional[str]]:
    """Возвращает (state, data, msg_id). msg_id — строка Message.body.mid из MAX API."""
    c = get_client()
    key = f"fsm:{user_id}"
    data = c.hgetall(key)
    if not data:
        return S.IDLE, {}, None
    state = data.get("state", S.IDLE)
    try:
        payload = json.loads(data.get("data", "{}"))
    except Exception:
        payload = {}
    raw_mid = data.get("msg_id")
    msg_id = str(raw_mid) if raw_mid else None
    return state, payload, msg_id


def set_state(user_id: int, state: str, msg_id: Optional[str] = None, **kwargs) -> None:
    """Устанавливает состояние и обновляет data (merge)."""
    c = get_client()
    key = f"fsm:{user_id}"
    pipe = c.pipeline()
    pipe.hset(key, "state", state)
    current = c.hget(key, "data")
    try:
        data = json.loads(current) if current else {}
    except Exception:
        data = {}
    data.update(kwargs)
    pipe.hset(key, "data", json.dumps(data))
    if msg_id is not None:
        pipe.hset(key, "msg_id", str(msg_id))
    pipe.expire(key, FSM_TTL)
    pipe.execute()


def update_data(user_id: int, **kwargs) -> None:
    """Обновляет data без смены состояния."""
    c = get_client()
    key = f"fsm:{user_id}"
    current = c.hget(key, "data")
    try:
        data = json.loads(current) if current else {}
    except Exception:
        data = {}
    data.update(kwargs)
    c.hset(key, "data", json.dumps(data))
    c.expire(key, FSM_TTL)


def set_msg_id(user_id: int, msg_id) -> None:
    c = get_client()
    c.hset(f"fsm:{user_id}", "msg_id", str(msg_id))
    c.expire(f"fsm:{user_id}", FSM_TTL)


def clear(user_id: int) -> None:
    get_client().delete(f"fsm:{user_id}")