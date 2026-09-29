"""Конфигурация приложения. Все секреты берутся из переменных окружения."""
import os
import logging
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

# === Обязательные переменные ===
BOT_TOKEN = os.getenv("MAX_BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
REDIS_URL = os.getenv("REDIS_URL")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
WEBHOOK_URL = os.getenv("WEBHOOK_URL")

# === Опциональные с дефолтами ===
PORT = int(os.getenv("PORT", "80"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
# Стало:
MAX_API_BASE = os.getenv("MAX_API_BASE", "https://platform-api2.max.ru")
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0"))

# === Валидация обязательных переменных ===
_required = {
    "MAX_BOT_TOKEN": BOT_TOKEN,
    "DATABASE_URL": DATABASE_URL,
    "REDIS_URL": REDIS_URL,
    "WEBHOOK_SECRET": WEBHOOK_SECRET,
    "WEBHOOK_URL": WEBHOOK_URL,
    "ADMIN_USER_ID": ADMIN_USER_ID if ADMIN_USER_ID else None
}
_missing = [k for k, v in _required.items() if not v]
if _missing:
    raise RuntimeError(f"Отсутствуют обязательные переменные окружения: {', '.join(_missing)}")


# === Проверка формата DSN ===
# Ловит типовую ошибку деплоя: в переменную вставлено голое имя хоста аддона
# (например, amvera-<user>-cnpg-<project>-rw) без схемы/учётных данных.
def _validate_dsn(name: str, url: str, schemes: tuple[str, ...], example: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme.lower() not in schemes:
        raise RuntimeError(
            f"{name} должен быть URL со схемой {('/'.join(schemes))}://..., "
            f"а сейчас это '{url}'. Голого имени хоста недостаточно: нужны схема, "
            f"логин, пароль и имя базы. Пример: {example}"
        )
    if not parsed.hostname:
        raise RuntimeError(f"{name} не содержит хоста: '{url}'. Пример: {example}")


_validate_dsn(
    "DATABASE_URL",
    DATABASE_URL,
    ("postgresql", "postgres"),
    "postgresql://user:password@amvera-<user>-cnpg-<project>-rw:5432/<dbname>",
)
_validate_dsn("REDIS_URL", REDIS_URL, ("redis", "rediss"), "redis://:password@host:6379/0")

# === Бизнес-константы (из ТЗ) ===
MAX_LISTINGS_PER_SELLER = 5          # лимит активных объявлений на продавца
MAX_CITIES_PER_LISTING = 5           # лимит городов на одно объявление
MAX_PHOTOS_PER_LISTING = 5           # лимит фото на объявление
LISTING_AUTODELETE_DAYS = 30         # автоудаление через 30 дней
LISTINGS_PER_PAGE = 5                # объявлений на страницу каталога
MODERATION_QUEUE_ALERT = 5           # напоминание модератору, если очередь > 5
ADMIN_HOURLY_SUMMARY = True          # присылать админу сводку раз в час

# === Логирование ===
logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("bot")