"""Смена городов публикации — одна проверка для бота и мини-приложения.

Объявление может висеть в нескольких каналах (городах). Правка разрешает менять
этот набор: добавленный город уходит на модерацию в свой канал, снятый теряет пост.
Правила одинаковые в обоих интерфейсах, поэтому и живут в одном месте — иначе бот и
приложение начнут расходиться в том, что «можно».

Функция чистая: данные (текущие каналы, доступные, закреп) передаёт вызывающий —
так проще тестировать и не тащить сюда слой БД.
"""
from typing import Iterable, Optional

import logging

logger = logging.getLogger("bot.city_change")


class CityChangeError(Exception):
    """Отказ с текстом для человека: его показываем как есть."""

    def __init__(self, message: str, code: str = "invalid") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def plan_city_change(
    wanted: Iterable[int],
    current: Iterable[int],
    channels: Iterable[dict],
    pinned_channel: Optional[int] = None,
    limit: int = 5,
) -> dict:
    """Проверяет новый набор городов и возвращает план изменений.

    `channels` — все активные каналы (с `is_paused`), `pinned_channel` — канал, где
    объявление сейчас платно закреплено. Снимать город с закрепом **можно**: снимать
    объявления человек вправе всегда, а закреп вернётся к шапке канала (это делает
    вызывающая сторона по `pinned_removed`). Поле оставлено, чтобы вызывающий знал,
    где нужно освободить место.
    """
    wanted_list: list[int] = []
    for raw in wanted:
        try:
            cid = int(raw)
        except (TypeError, ValueError):
            # Пришло не число (например, название города) — это ошибка клиента, а не
            # повод падать с 500: отвечаем понятной ошибкой и просим обновить страницу
            raise CityChangeError(
                "Не удалось прочитать выбранные города — обновите страницу.",
                "bad_city",
            )
        if cid not in wanted_list:
            wanted_list.append(cid)
    if not wanted_list:
        raise CityChangeError("Оставьте хотя бы один город.", "empty")
    if len(wanted_list) > limit:
        raise CityChangeError(f"Городов может быть не больше {limit}.", "limit")

    current_list: list[int] = []
    for cid in current:
        try:
            current_list.append(int(cid))
        except (TypeError, ValueError):
            logger.warning("В текущих городах объявления не число: %r", cid)
    if not set(wanted_list) & set(current_list):
        raise CityChangeError(
            "Оставьте город, где объявление уже опубликовано.", "new_only"
        )

    known = {int(ch["channel_id"]): ch for ch in channels}
    for cid in wanted_list:
        if cid in current_list:
            continue
        channel = known.get(cid)
        if not channel or channel.get("is_paused"):
            raise CityChangeError(
                "Этот город сейчас не принимает новые объявления.", "city_paused"
            )

    removed = [cid for cid in current_list if cid not in wanted_list]
    pinned_removed = (
        [int(pinned_channel)]
        if pinned_channel and int(pinned_channel) in removed
        else []
    )
    return {
        "added": [cid for cid in wanted_list if cid not in current_list],
        "removed": removed,
        "pinned_removed": pinned_removed,
    }
