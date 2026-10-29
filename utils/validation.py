"""Проверка и нормализация пользовательского ввода.

Один модуль на всё, что приходит от человека: текст объявления, поиск, цены,
числа из callback-ов. Правило простое — **в SQL и в разметку уходит только
проверенное значение**, а всё, что не прошло проверку, отбрасывается с понятной
ошибкой, а не уходит в базу «как есть».
"""
import re
from typing import Optional

# Управляющие символы (кроме перевода строки и табуляции): их можно прислать
# в тексте и они ломают вёрстку сообщений, логи и разбор данных.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

# Метки LIKE/ILIKE в Postgres: без экранирования «%» и «_» из запроса становятся
# шаблоном — «%» находит вообще всё, «_» — любой символ.
_LIKE_SPECIAL = re.compile(r"([\\%_])")

PRICE_MAX = 999_999_999.99      # верхняя граница цены товара и цены размещения
TITLE_MIN, TITLE_MAX = 3, 100
DESCRIPTION_MAX = 1000
CONTACT_MIN, CONTACT_MAX = 3, 255
EMAIL_MAX = 100                  # длина колонки payments.email
QUERY_MAX = 100                  # длина поискового запроса
QUERY_WORDS_MAX = 10             # слов в запросе
QUERY_WORD_MAX = 32              # длина одного слова

# Контакт, который состоит только из номера: цифры, пробелы и обычные разделители
_PHONE_ONLY = re.compile(r"^\+?[\d\s()\-]{7,25}$")

# Почта для чека: намеренно простой шаблон — цель не «идеальный RFC», а отсечь
# опечатки вроде двух «@», пробела или домена без точки.
_EMAIL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")


def clean_text(value: Optional[str], limit: Optional[int] = None) -> str:
    """Убирает управляющие и невидимые символы, обрезает пробелы и длину.

    Невидимые символы (zero-width, переопределение направления текста) убираем
    отдельно: ими можно подделать вид объявления в ленте канала.
    """
    text = str(value or "")
    text = _CONTROL_CHARS.sub("", text)
    text = _ZERO_WIDTH.sub("", text)
    text = text.replace("\r\n", "\n").strip()
    if limit is not None and len(text) > limit:
        text = text[:limit].rstrip()
    return text


def escape_like(value: str) -> str:
    """Экранирует метки LIKE, чтобы «%» из запроса не стал шаблоном."""
    return _LIKE_SPECIAL.sub(r"\\\1", str(value or ""))


def likeword(value: str) -> str:
    """Образец `%слово%` с экранированными метками LIKE."""
    return f"%{escape_like(value)}%"


def parse_price(raw: Optional[str]) -> tuple[Optional[float], Optional[str]]:
    """Строгий разбор цены. Возвращает (значение, текст ошибки).

    `float()` тут не годится: он принимает «1e400» (бесконечность), «nan» и «-inf»,
    а такие числа ломают вставку в DECIMAL и вывод в сообщении.
    """
    text = clean_text(raw, 40).replace(" ", "").replace("₽", "")
    if text.lower() in ("бесплатно", "free"):
        return 0.0, None
    text = text.replace(",", ".")
    # До 9 цифр в целой части и до 2 — в дробной: 999 999 999,99
    if not re.fullmatch(r"\d{1,9}(\.\d{1,2})?", text):
        return None, "Цена должна быть числом, например 1500 или 1500,50."
    value = float(text)
    if value > PRICE_MAX:
        return None, f"Цена слишком большая: максимум {PRICE_MAX:,.2f} ₽.".replace(",", " ")
    return value, None


def valid_title(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Название объявления: 3–100 символов после очистки."""
    text = clean_text(raw, TITLE_MAX + 50)
    if not TITLE_MIN <= len(text) <= TITLE_MAX:
        return None, f"Название должно быть {TITLE_MIN}–{TITLE_MAX} символов."
    return text, None


def valid_description(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Описание: до 1000 символов. Длиннее — обрезаем и говорим об этом."""
    text = clean_text(raw, DESCRIPTION_MAX + 1)
    if len(text) > DESCRIPTION_MAX:
        return text[:DESCRIPTION_MAX].rstrip(), (
            f"Описание обрезано до {DESCRIPTION_MAX} символов."
        )
    return (text or None), None


def normalize_contact_phone(text: str) -> str:
    """Телефон без «+» приводим к виду «+7XXXXXXXXXX».

    MAX отдаёт контакт из кнопки «Поделиться контактом» цифрами без плюса
    (`79384044419`), и объявление публиковалось с «номером», который не выглядит
    как телефон. Если в контакте есть ещё текст («Марина, 8 900…») — не трогаем:
    переформатировать чужие слова нельзя.
    """
    text = (text or "").strip()
    if not text or "+" in text or not _PHONE_ONLY.match(text):
        return text
    digits = re.sub(r"\D", "", text)
    if len(digits) == 11 and digits[0] in "78":
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    else:
        return text
    return "+" + digits


def valid_contact(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Контакт: 3–255 символов (ограничение колонки в БД)."""
    text = clean_text(raw, CONTACT_MAX + 50)
    text = normalize_contact_phone(text)
    if len(text) < CONTACT_MIN:
        return None, "Контакт слишком короткий."
    if len(text) > CONTACT_MAX:
        return None, f"Контакт слишком длинный: максимум {CONTACT_MAX} символов."
    return text, None


def valid_email(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Почта для чека: необязательное поле, но если заполнено — проверяем формат.

    Возвращает `(адрес, ошибка)`. Пустая строка ошибкой не считается — вызывающая
    сторона решает, обязательно ли поле (у нас — нет).
    """
    text = clean_text(raw, EMAIL_MAX + 20).strip()
    if not text:
        return "", None
    if len(text) > EMAIL_MAX:
        return None, f"Адрес слишком длинный: максимум {EMAIL_MAX} символов."
    if " " in text or text.count("@") != 1:
        return None, "Похоже, в адресе опечатка. Пример: name@mail.ru"
    local, domain = text.split("@")
    if not local or not domain or "." not in domain:
        return None, "Похоже, в адресе опечатка. Пример: name@mail.ru"
    if domain.startswith(".") or domain.endswith(".") or ".." in text:
        return None, "Похоже, в адресе опечатка. Пример: name@mail.ru"
    if not _EMAIL_RE.match(text):
        return None, "Похоже, в адресе опечатка. Пример: name@mail.ru"
    return text.lower(), None


def clean_query(raw: Optional[str]) -> str:
    """Поисковый запрос: не длиннее 100 символов, не больше 10 слов по 32 символа.

    Ограничения нужны не для красоты: запрос уходит в шаблон LIKE, и строка
    из тысяч слов превращается в тяжёлый запрос к базе.
    """
    text = clean_text(raw, QUERY_MAX * 4)
    words = [w for w in text.split() if w][:QUERY_WORDS_MAX]
    words = [w[:QUERY_WORD_MAX] for w in words]
    return " ".join(words)[:QUERY_MAX]


def safe_int(value, default: Optional[int] = None) -> Optional[int]:
    """Целое из чего угодно без исключений: мусор → default."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def payload_int(payload: str, default: Optional[int] = None) -> Optional[int]:
    """Число из callback-payload вида `prefix:123` (без исключений)."""
    return safe_int(str(payload or "").rsplit(":", 1)[-1], default)
