"""Пересборка кнопок в уже опубликованных постах.

Зачем: кнопки поста — часть сообщения, поэтому смена их состава (например, «Подать
объявление» вместо «Пожаловаться») не долетает до старых постов сама. Скрипт проходит
по опубликованным постам и переписывает текст и вложения с актуальной клавиатурой.

Запуск (там, где доступны переменные окружения бота — например в консоли Amvera):

    python tools/refresh_post_buttons.py            # показать, что изменилось бы
    python tools/refresh_post_buttons.py --apply    # обновить посты

Безопасно: текст поста берётся из тех же данных объявления, фото — из сохранённых
payload'ов, поэтому пост пересобирается как при публикации.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import BOT_TOKEN  # noqa: E402
from database import init_db  # noqa: E402
from handlers.publishing import refresh_post_buttons  # noqa: E402
from max_api import MaxAPI  # noqa: E402


async def main(apply: bool) -> int:
    if not BOT_TOKEN:
        print("MAX_BOT_TOKEN не задан — запускать нужно там, где есть переменные окружения бота")
        return 2
    init_db()
    api = MaxAPI(BOT_TOKEN)
    try:
        report = await refresh_post_buttons(api, apply=apply)
    finally:
        await api.close()

    print(f"Постов найдено: {report['total']}")
    if not apply:
        print("Режим проверки: ничего не изменено. Запустите с --apply, чтобы обновить.")
        return 0
    print(f"Обновлено: {report['updated']}, ошибок: {report['failed']}")
    for line in report["errors"][:20]:
        print("  ✗", line)
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Пересобрать кнопки в опубликованных постах")
    parser.add_argument("--apply", action="store_true", help="действительно обновить посты")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.apply)))
