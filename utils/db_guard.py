"""Поведение бота, когда база данных недоступна.

Зачем отдельный модуль: без него пользователь видел «прыжки» между экранами.
База падала (SSL EOF при рестарте Postgres), проверка согласия не могла прочитать
данные и показывала первый экран, а нажатия на кнопки ничего не меняли — со стороны
это выглядело так, будто бот телепортирует по меню и не реагирует на кнопки.

Правило: если база недоступна, **никакой навигации**. Одна понятная плашка
«сервис временно недоступен», и всё. Плашка эфемерная (общая механика уведомлений),
поэтому после восстановления она исчезнет сама.
"""
import time

from database import db_available, db_down_since, db_last_error
from max_api import MaxAPI

DB_NOTICE_TEXT = (
    "🛠 Сервис временно недоступен: техническая неполадка на нашей стороне, "
    "она уже известна.\n\n"
    "Подождите пару минут и нажмите кнопку ещё раз — сейчас кнопки не работают, "
    "чтобы не сбивать ваши действия."
)

# Не спамим одному человеку чаще раза в 5 минут
NOTICE_INTERVAL_SECONDS = 300
_last_notice: dict[int, float] = {}
# И отдельно — админу, чтобы он видел аварию без чтения логов
ADMIN_NOTICE_INTERVAL_SECONDS = 900
_last_admin_notice: float | None = None


def db_ready() -> bool:
    """Можно ли сейчас обрабатывать действие пользователя."""
    return db_available()


def reset_notice_state() -> None:
    """Сбрасывает троттлинг (используется в тестах)."""
    global _last_admin_notice
    _last_notice.clear()
    _last_admin_notice = None


async def notify_unavailable(api: MaxAPI, user_id: int, admin_id: int = 0) -> None:
    """Говорит пользователю (и один раз админу), что сервис временно недоступен."""
    global _last_admin_notice
    from utils import notify

    now = time.monotonic()
    # «Ещё не отправляли» — это None, а не 0.0: на свежем контейнере monotonic()
    # может быть меньше интервала, и тогда первое сообщение не уходило вовсе.
    last = _last_notice.get(user_id)
    if last is None or now - last >= NOTICE_INTERVAL_SECONDS:
        _last_notice[user_id] = now
        try:
            await notify.send_warning(api, user_id, DB_NOTICE_TEXT)
        except Exception:  # noqa: BLE001 — сообщение не должно ломать обработку
            pass
    if admin_id and (
        _last_admin_notice is None
        or now - _last_admin_notice >= ADMIN_NOTICE_INTERVAL_SECONDS
    ):
        _last_admin_notice = now
        since = db_down_since()
        details = f"\nПоследняя ошибка: {db_last_error()}" if db_last_error() else ""
        minutes = f" (уже {int((now - since) // 60)} мин)" if since else ""
        try:
            await notify.send_warning(
                api, admin_id,
                f"⚠️ База данных недоступна{minutes}.\n"
                f"Бот отвечает пользователям плашкой «сервис недоступен» и не "
                f"обрабатывает кнопки.{details}",
            )
        except Exception:  # noqa: BLE001
            pass
