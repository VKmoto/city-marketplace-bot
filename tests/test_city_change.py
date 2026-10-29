"""Смена городов объявления: одна проверка на бота и мини-приложение."""
import pytest

from utils.city_change import CityChangeError, plan_city_change

CHANNELS = [
    {"channel_id": -100, "city": "Москва", "is_paused": False},
    {"channel_id": -200, "city": "Геленджик", "is_paused": False},
    {"channel_id": -300, "city": "Сочи", "is_paused": True},
]


def test_adding_a_city():
    plan = plan_city_change([-100, -200], [-100], CHANNELS)
    assert plan == {"added": [-200], "removed": [], "pinned_removed": []}


def test_removing_a_city():
    plan = plan_city_change([-100], [-100, -200], CHANNELS)
    assert plan == {"added": [], "removed": [-200], "pinned_removed": []}


def test_same_set_means_no_changes():
    assert plan_city_change([-100], [-100], CHANNELS) == {
        "added": [], "removed": [], "pinned_removed": [],
    }


def test_needs_at_least_one_city():
    with pytest.raises(CityChangeError) as error:
        plan_city_change([], [-100], CHANNELS)
    assert error.value.code == "empty"


def test_limit_is_respected():
    with pytest.raises(CityChangeError) as error:
        plan_city_change([-100, -200], [-100], CHANNELS, limit=1)
    assert error.value.code == "limit"


def test_cannot_keep_only_new_cities():
    """Оставить только новый город нельзя: объявление уже висит в другом."""
    with pytest.raises(CityChangeError) as error:
        plan_city_change([-200], [-100], CHANNELS)
    assert error.value.code == "new_only"
    assert "уже опубликовано" in error.value.message


def test_paused_city_cannot_be_added():
    with pytest.raises(CityChangeError) as error:
        plan_city_change([-100, -300], [-100], CHANNELS)
    assert error.value.code == "city_paused"


def test_paused_city_can_stay():
    """Город на паузе, где объявление уже есть, снимать не обязательно."""
    plan = plan_city_change([-300], [-300, -100], CHANNELS)
    assert plan["removed"] == [-100]


def test_city_name_instead_of_id_is_a_clear_error():
    """Приложение однажды прислало названия городов — это ошибка клиента, не 500."""
    with pytest.raises(CityChangeError) as error:
        plan_city_change(["Варениковская"], [-100], CHANNELS)

    assert error.value.code == "bad_city"
    assert "обновите страницу" in error.value.message


def test_pinned_city_can_be_removed():
    """Объявление можно убрать из города с платным закрепом: шапка вернётся сама."""
    plan = plan_city_change([-100], [-100, -200], CHANNELS, pinned_channel=-200)
    assert plan["removed"] == [-200]
    assert plan["pinned_removed"] == [-200], "закреп этого канала надо освободить"


def test_pinned_city_kept_means_nothing_to_release():
    plan = plan_city_change([-100, -200], [-100, -200], CHANNELS, pinned_channel=-200)
    assert plan["pinned_removed"] == []
