"""Конфигурация приложения. Все секреты берутся из переменных окружения."""
import os
import logging
import re
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

# Версия приложения — пишется в лог при старте. Нужна, чтобы сразу видеть, какой код
# реально запущен (Amvera иногда не подтягивает свежий коммит из GitHub).
APP_VERSION = "0.2.1"

# Пояс для показа времени пользователю: в контейнере Amvera время UTC,
# а проект работает в России. Влияет только на отображение, не на хранение.
TIMEZONE = (os.getenv("TIMEZONE") or "Europe/Moscow").strip() or "Europe/Moscow"

# === Обязательные переменные ===
BOT_TOKEN = os.getenv("MAX_BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
REDIS_URL = os.getenv("REDIS_URL")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
WEBHOOK_URL = os.getenv("WEBHOOK_URL")


def _env_int(name: str, default: int) -> int:
    """int из env с понятной ошибкой вместо ValueError на импорте."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} должен быть целым числом, а сейчас '{raw}'") from exc


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "да")


# === Опциональные с дефолтами ===
PORT = _env_int("PORT", 80)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
MAX_API_BASE = os.getenv("MAX_API_BASE", "https://platform-api2.max.ru")
# ADMIN_USER_ID необязателен: без него просто нет админ-панели и часовой сводки.
ADMIN_USER_ID = _env_int("ADMIN_USER_ID", 0)

# === Валидация обязательных переменных ===
_required = {
    "MAX_BOT_TOKEN": BOT_TOKEN,
    "DATABASE_URL": DATABASE_URL,
    "WEBHOOK_SECRET": WEBHOOK_SECRET,
    "WEBHOOK_URL": WEBHOOK_URL,
}
# REDIS_URL необязателен: без него состояния FSM и счётчики rate-limit хранятся
# в памяти процесса (бот работает, но состояния не переживут перезапуск).
_missing = [k for k, v in _required.items() if not v]
if _missing:
    raise RuntimeError(f"Отсутствуют обязательные переменные окружения: {', '.join(_missing)}")

# Секрет вебхука MAX присылает в заголовке X-Max-Bot-Api-Secret;
# API требует 5–256 символов из набора A-Za-z0-9_-
if not re.fullmatch(r"[A-Za-z0-9_-]{5,256}", WEBHOOK_SECRET):
    raise RuntimeError(
        "WEBHOOK_SECRET должен состоять из 5–256 символов A-Za-z0-9_- , "
        f"а сейчас это '{WEBHOOK_SECRET}' (требование MAX Bot API)."
    )

# MAX принимает вебхук только по HTTPS и без порта в URL
if not WEBHOOK_URL.startswith("https://"):
    raise RuntimeError(
        f"WEBHOOK_URL должен начинаться с https:// (требование MAX Bot API), "
        f"а сейчас это '{WEBHOOK_URL}'."
    )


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
# Если REDIS_URL задан — проверяем формат; пустое значение допустимо (память процесса).
if (REDIS_URL or "").strip():
    _validate_dsn("REDIS_URL", REDIS_URL, ("redis", "rediss"), "redis://:password@host:6379/0")

# === Бизнес-константы (из ТЗ) ===
# Глубина дерева категорий: 1 — только корневые, 3 — корень → подкатегория → подподкатегория
MAX_CATEGORY_LEVELS = _env_int("MAX_CATEGORY_LEVELS", 3)
if MAX_CATEGORY_LEVELS < 1:
    MAX_CATEGORY_LEVELS = 1
MAX_LISTINGS_PER_SELLER = _env_int("MAX_LISTINGS_PER_SELLER", 20)  # активных на продавца
if MAX_LISTINGS_PER_SELLER < 1:
    raise RuntimeError(
        f"MAX_LISTINGS_PER_SELLER должен быть 1 или больше, а сейчас '{MAX_LISTINGS_PER_SELLER}'"
    )
MAX_CITIES_PER_LISTING = 5           # лимит городов на одно объявление
MAX_PHOTOS_PER_LISTING = 5           # лимит фото на объявление
LISTING_AUTODELETE_DAYS = 30         # автоудаление через 30 дней
LISTING_EXPIRY_WARNING_DAYS = 3      # за сколько дней предупреждать продавца

# === Продвижение и оплата ===
# Цена задаётся в переменных Amvera за 3 дня; 7 дней = ×2, 30 дней = ×8.
PROMOTION_ENABLED = _env_bool("PROMOTION_ENABLED", True)
PROMOTION_BASE_PRICE = _env_int("PROMOTION_BASE_PRICE", 99)
if PROMOTION_BASE_PRICE <= 0:
    raise RuntimeError(
        f"PROMOTION_BASE_PRICE должен быть больше нуля, а сейчас '{PROMOTION_BASE_PRICE}'"
    )
PROMOTION_PRICES = {
    3: PROMOTION_BASE_PRICE,
    7: PROMOTION_BASE_PRICE * 2,
    30: PROMOTION_BASE_PRICE * 8,
}

# Закреп объявления в канале города. Место в шапке одно, поэтому дороже выделения
# и задаётся отдельными переменными, а не множителем: 299 / 599 / 1990 ₽.
PIN_PRICES = {
    3: _env_int("PIN_PRICE_3", 299),
    7: _env_int("PIN_PRICE_7", 599),
    30: _env_int("PIN_PRICE_30", 1990),
}
if any(price <= 0 for price in PIN_PRICES.values()):
    raise RuntimeError(
        "Цены закрепа (PIN_PRICE_3/7/30) должны быть больше нуля"
    )
# Платёжный провайдер. Пока реквизитов нет, работает ручное подтверждение админом.
PAYMENT_PROVIDER = os.getenv("PAYMENT_PROVIDER", "").strip().lower()  # yookassa | yoomoney

# Редакция юридических документов (Политика, Согласие, Оферта). Меняется при
# публикации новой редакции: бот заново попросит согласие у тех, кто принял старую.
LEGAL_VERSION = os.getenv("LEGAL_VERSION", "2026-10-25").strip() or "2026-10-25"

# Максимальная версия TLS для наших исходящих запросов: ТСПУ на маршрутах
# иногда ломает TLS 1.3, поэтому по умолчанию прижимаемся к 1.2.
TLS_MAX_VERSION = (os.getenv("TLS_MAX_VERSION") or "1.2").strip()

# Ежедневная резервная копия базы: приходит админу в MAX файлом JSON.
# Час — местное время (TIMEZONE), по умолчанию 02:00.
BACKUP_ENABLED = _env_bool("BACKUP_ENABLED", True)
BACKUP_HOUR = _env_int("BACKUP_HOUR", 2)
if not 0 <= BACKUP_HOUR <= 23:
    raise RuntimeError(f"BACKUP_HOUR должен быть от 0 до 23, а сейчас '{BACKUP_HOUR}'")

# Сколько дней хранить содержание снятого объявления (Политика п. 6.5 — не более 30).
# Возраст считается от listings.deleted_at; строки с платежами не удаляются,
# а обезличиваются — их требует налоговый учёт.
LISTINGS_RETENTION_DAYS = _env_int("LISTINGS_RETENTION_DAYS", 30)
if LISTINGS_RETENTION_DAYS < 1:
    raise RuntimeError("LISTINGS_RETENTION_DAYS должен быть 1 или больше")

# Сколько дней хранить платёжные записи. Налог считается по итогам месяца
# в сервисе ЮKassa и «Мой налог», поэтому в базе бота суммы нужны недолго —
# только чтобы завершить начатые оплаты и разобрать спорные случаи.
PAYMENTS_RETENTION_DAYS = _env_int("PAYMENTS_RETENTION_DAYS", 60)
if PAYMENTS_RETENTION_DAYS < 7:
    raise RuntimeError(
        "PAYMENTS_RETENTION_DAYS меньше 7 дней опасен: недоплаченные заявки "
        "могут быть удалены раньше, чем истечёт срок оплаты"
    )

# Ежемесячная сводка по платежам: приходит админу 1-го числа в указанный час.
MONTHLY_REPORT_ENABLED = _env_bool("MONTHLY_REPORT_ENABLED", True)
MONTHLY_REPORT_HOUR = _env_int("MONTHLY_REPORT_HOUR", 10)
if not 0 <= MONTHLY_REPORT_HOUR <= 23:
    raise RuntimeError(
        f"MONTHLY_REPORT_HOUR должен быть от 0 до 23, а сейчас '{MONTHLY_REPORT_HOUR}'"
    )

YOOKASSA_SHOP_ID = os.getenv("YOOKASSA_SHOP_ID", "").strip()
YOOKASSA_SECRET_KEY = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
# Секреты «старого» протокола и кошелька ЮMoney — нужны только при их использовании
YOOKASSA_PAYMENT_PASSWORD = os.getenv("YOOKASSA_PAYMENT_PASSWORD", "")
YOOMONEY_NOTIFICATION_SECRET = os.getenv("YOOMONEY_NOTIFICATION_SECRET", "")
# Куда ЮKassa вернёт покупателя после оплаты (по умолчанию — страница бота).
# Пустая переменная в панели — частая причина отказа: ЮKassa отклоняет платёж
# без корректного return_url, поэтому пустоту заменяем значением по умолчанию.
PAYMENT_RETURN_URL = (
    os.getenv("PAYMENT_RETURN_URL", "").strip()
    or f"{WEBHOOK_URL.rstrip('/')}/pay/success"
)
LISTINGS_PER_PAGE = 5                # объявлений на страницу каталога
MODERATION_QUEUE_ALERT = 5           # напоминание модератору, если очередь > 5
ADMIN_HOURLY_SUMMARY = True          # присылать админу сводку раз в час

# Куда ведёт кнопка «Написать админу» в шапке каналов. По умолчанию — личный профиль
# владельца сервиса в MAX; можно поменять переменной, не трогая код.
ADMIN_CONTACT_URL = (
    os.getenv("ADMIN_CONTACT_URL", "").strip()
    or "https://max.ru/u/f9LHodD0cOI5wdE0usZY6YgTwomIz7ETX-pYAKZyuP6oQKe-14i9eifHiac"
)

# === Логирование ===
logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("bot")