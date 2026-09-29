"""Тесты FSM на fakeredis."""
import pytest

from utils import fsm
from utils.fsm import S


def test_initial_state_empty(fake_redis):
    state, data, msg_id = fsm.get_state(123)
    assert state == S.IDLE
    assert data == {}
    assert msg_id is None


def test_set_and_get_state(fake_redis):
    fsm.set_state(123, S.SELLER_TITLE, title_hint="x")
    state, data, msg_id = fsm.get_state(123)
    assert state == S.SELLER_TITLE
    assert data == {"title_hint": "x"}
    assert msg_id is None


def test_msg_id_is_string_mid(fake_redis):
    fsm.set_state(123, S.SELLER_CITY)
    fsm.set_msg_id(123, "abc.999")
    state, data, msg_id = fsm.get_state(123)
    assert msg_id == "abc.999"
    assert isinstance(msg_id, str)


def test_update_data_merges(fake_redis):
    fsm.set_state(123, S.SELLER_PRICE, title="стол")
    fsm.update_data(123, price=150.0)
    _, data, _ = fsm.get_state(123)
    assert data == {"title": "стол", "price": 150.0}


def test_clear(fake_redis):
    fsm.set_state(123, S.SELLER_TITLE)
    fsm.clear(123)
    state, _, _ = fsm.get_state(123)
    assert state == S.IDLE


def test_ttl_is_set(fake_redis):
    fsm.set_state(123, S.SELLER_TITLE)
    assert fake_redis.ttl("fsm:123") > 0
