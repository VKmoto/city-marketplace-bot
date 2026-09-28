"""Конфигурация приложения. Все секреты берутся из переменных окружения."""
import os
import logging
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