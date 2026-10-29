"""Пул соединений PostgreSQL + инициализация схемы."""
import logging
import time
from decimal import Decimal

import psycopg2
from psycopg2 import pool, extras
from config import DATABASE_URL
from utils.money import split_amount

logger = logging.getLogger("bot.db")
_pool: pool.ThreadedConnectionPool | None = None

# Доступность базы. Когда Postgres недоступен (SSL EOF, рестарт, простой у хостера),
# каждый обработчик падал на таймауте, а пользователь видел прыжки между экранами:
# согласие вместо меню, «галочки не ставятся» и т. п. Поэтому ошибку соединения
# запоминаем и следующие запросы коротко отклоняем, а бот отвечает одной понятной
# плашкой «сервис недоступен» вместо навигации наугад.
DB_COOLDOWN_SECONDS = 15
_db_down_until = 0.0
_db_down_since: float | None = None
_db_last_error = ""


class DBUnavailable(RuntimeError):
    """База временно недоступна: запрос даже не пытались выполнить."""


def mark_db_unavailable(exc=None) -> None:
    """Запоминает сбой соединения: ближайшие N секунд базу не трогаем."""
    global _db_down_until, _db_down_since, _db_last_error
    now = time.monotonic()
    if _db_down_since is None:
        _db_down_since = now
        logger.error("База недоступна: %s", exc or "нет соединения")
    _db_down_until = now + DB_COOLDOWN_SECONDS
    if exc:
        _db_last_error = str(exc)[:300]


def mark_db_available() -> None:
    """Сбрасывает отметку о недоступности: запрос прошёл."""
    global _db_down_until, _db_down_since, _db_last_error
    if _db_down_since is not None:
        logger.info("База снова доступна (была недоступна %.0f с)",
                    time.monotonic() - _db_down_since)
    _db_down_until = 0.0
    _db_down_since = None
    _db_last_error = ""


def db_available() -> bool:
    """Можно ли сейчас обращаться к базе (после сбоя — с паузой)."""
    if _db_down_since is None:
        return True
    if time.monotonic() >= _db_down_until:
        return True
    return False


def db_down_since() -> float | None:
    """Монотонное время начала текущего сбоя (или None)."""
    return _db_down_since


def db_last_error() -> str:
    """Текст последней ошибки соединения — для диагностики в логе и админке."""
    return _db_last_error

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id BIGINT PRIMARY KEY,
    username VARCHAR(255),
    -- ссылка на профиль вида max.ru/u/<хеш>: у людей нет ника, и её знает только сам человек
    profile_link TEXT,
    role VARCHAR(20) DEFAULT 'user',
    is_blocked BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS channels (
    channel_id BIGINT PRIMARY KEY,
    title VARCHAR(255) NOT NULL,
    city VARCHAR(100) NOT NULL,
    owner_user_id BIGINT REFERENCES users(user_id),
    is_active BOOLEAN DEFAULT TRUE,
    is_paused BOOLEAN DEFAULT FALSE,
    pause_reason TEXT,
    -- публичный канал или приватный (по ссылке-приглашению); NULL — ещё не узнали
    is_public BOOLEAN,
    cooperation_ended_at TIMESTAMP,
    cooperation_ended_by BIGINT REFERENCES users(user_id),
    -- текст шапки канала: NULL — стандартный из кода, иначе свой текст админа
    header_text TEXT,
    -- mid опубликованной шапки: по нему обновляем текст, не угадывая по началу
    header_mid TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS moderators (
    user_id BIGINT REFERENCES users(user_id),
    channel_id BIGINT REFERENCES channels(channel_id),
    assigned_at TIMESTAMP DEFAULT NOW(),
    PRIMARY KEY (user_id, channel_id)
);

CREATE TABLE IF NOT EXISTS categories (
    category_id SERIAL PRIMARY KEY,
    parent_id INT REFERENCES categories(category_id) ON DELETE RESTRICT,
    name VARCHAR(100) NOT NULL,
    emoji VARCHAR(10),
    sort_order INT DEFAULT 0
);

CREATE TABLE IF NOT EXISTS listings (
    listing_id SERIAL PRIMARY KEY,
    seller_id BIGINT REFERENCES users(user_id),
    category_id INT REFERENCES categories(category_id),
    title VARCHAR(255) NOT NULL,
    description TEXT,
    price DECIMAL(10,2),
    contact_info VARCHAR(255),
    status VARCHAR(20) DEFAULT 'pending',
    is_promoted BOOLEAN DEFAULT FALSE,
    promoted_until TIMESTAMP,
    -- когда включили выделение: по нему в каталоге виден порядок очереди
    promoted_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW(),
    moderated_at TIMESTAMP,
    moderated_by BIGINT REFERENCES users(user_id),
    expiry_warned_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS listing_channels (
    listing_id INT REFERENCES listings(listing_id) ON DELETE CASCADE,
    channel_id BIGINT REFERENCES channels(channel_id),
    message_id TEXT,
    status VARCHAR(20) DEFAULT 'pending',
    rejection_reason TEXT,
    PRIMARY KEY (listing_id, channel_id)
);

CREATE TABLE IF NOT EXISTS listing_photos (
    photo_id SERIAL PRIMARY KEY,
    listing_id INT REFERENCES listings(listing_id) ON DELETE CASCADE,
    -- TEXT, а не VARCHAR(255): сюда пишется JSON payload фото от MAX, он длиннее
    file_id TEXT,
    sort_order INT DEFAULT 0
);

CREATE TABLE IF NOT EXISTS payments (
    payment_id SERIAL PRIMARY KEY,
    listing_id INT REFERENCES listings(listing_id),
    user_id BIGINT REFERENCES users(user_id),
    amount DECIMAL(10,2),
    days INT DEFAULT 0,
    provider VARCHAR(30) DEFAULT 'manual',
    status VARCHAR(20) DEFAULT 'pending',
    external_id VARCHAR(255),
    created_at TIMESTAMP DEFAULT NOW(),
    paid_at TIMESTAMP,
    email VARCHAR(100)
);

CREATE TABLE IF NOT EXISTS dialogs (
    dialog_id SERIAL PRIMARY KEY,
    listing_id INT REFERENCES listings(listing_id),
    buyer_id BIGINT REFERENCES users(user_id),
    seller_id BIGINT REFERENCES users(user_id),
    created_at TIMESTAMP DEFAULT NOW(),
    last_message_at TIMESTAMP DEFAULT NOW(),
    is_active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS messages (
    message_id SERIAL PRIMARY KEY,
    dialog_id INT REFERENCES dialogs(dialog_id) ON DELETE CASCADE,
    sender_id BIGINT REFERENCES users(user_id),
    text TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

-- Журнал действий: кто одобрил, отклонил, снял модератора, поставил канал на паузу.
-- Без внешних ключей: запись в журнал не должна падать из-за отсутствия пользователя.
CREATE TABLE IF NOT EXISTS audit_log (
    log_id SERIAL PRIMARY KEY,
    actor_id BIGINT,
    action VARCHAR(50) NOT NULL,
    entity VARCHAR(30),
    entity_id TEXT,
    channel_id BIGINT,
    details TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

-- Тихий режим уведомлений. channel_id = 0 означает «все каналы» (использует админ).
CREATE TABLE IF NOT EXISTS moderation_mutes (
    user_id BIGINT NOT NULL,
    channel_id BIGINT NOT NULL DEFAULT 0,
    until TIMESTAMP NOT NULL,
    created_at TIMESTAMP DEFAULT NOW(),
    PRIMARY KEY (user_id, channel_id)
);

-- Жалобы покупателей на объявления. Один пользователь — одна жалоба на объявление.
CREATE TABLE IF NOT EXISTS reports (
    report_id SERIAL PRIMARY KEY,
    listing_id INT REFERENCES listings(listing_id) ON DELETE CASCADE,
    channel_id BIGINT,
    reporter_id BIGINT,
    reason VARCHAR(50),
    comment TEXT,
    status VARCHAR(20) DEFAULT 'new',
    created_at TIMESTAMP DEFAULT NOW(),
    reviewed_at TIMESTAMP,
    reviewed_by BIGINT
);

-- Платное размещение в разделе канала. Цену задаёт владелец канала: цена на узел
-- действует и на его подкатегории. Нет строки — размещение в этом разделе бесплатное.
CREATE TABLE IF NOT EXISTS channel_placement_prices (
    channel_id BIGINT NOT NULL,
    category_id INT NOT NULL,
    price DECIMAL(10,2) NOT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    updated_at TIMESTAMP DEFAULT NOW(),
    PRIMARY KEY (channel_id, category_id)
);

-- Разнесение платежа по каналам — единица учёта начислений каналу.
-- Размещение даёт одну строку (свой канал), выделение делится поровну между
-- каналами, где объявление опубликовано. Выплата помечает строки, а не платёж:
-- иначе оплата одного канала закрывала бы начисления другому.
CREATE TABLE IF NOT EXISTS payment_channels (
    payment_channel_id SERIAL PRIMARY KEY,
    payment_id INT REFERENCES payments(payment_id) ON DELETE CASCADE,
    channel_id BIGINT NOT NULL,
    amount DECIMAL(10,2) NOT NULL,
    payout_id INT,
    created_at TIMESTAMP DEFAULT NOW(),
    UNIQUE (payment_id, channel_id)
);

-- Выплаты владельцам каналов: админ перечисляет вручную, бот считает начисления.
-- payments.payout_id связывает платёж с выплатой, в которую он вошёл.
CREATE TABLE IF NOT EXISTS channel_payouts (
    payout_id SERIAL PRIMARY KEY,
    channel_id BIGINT,
    amount DECIMAL(10,2),
    owner_share_percent INT,
    payments_count INT,
    created_at TIMESTAMP DEFAULT NOW(),
    created_by BIGINT,
    tax_percent INT DEFAULT 0
);

-- Ключи попыток отправки из мини-приложения. Redis на Amvera часто недоступен,
-- поэтому идемпотентность живёт в базе: переживает перезапуск контейнера, в
-- отличие от словаря в памяти процесса. Просроченная запись считается свободной.
CREATE TABLE IF NOT EXISTS miniapp_attempts (
    attempt_key TEXT PRIMARY KEY,
    listing_id INT,
    created_at TIMESTAMP DEFAULT NOW(),
    expires_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_miniapp_attempts_expires ON miniapp_attempts(expires_at);

-- Платный закреп объявления в канале города. Место в шапке одно, поэтому строка
-- на канал: channel_id — первичный ключ. header_mid помнит нашу шапку, чтобы
-- вернуть её после окончания срока. Колонка называется pinned_until, а не until:
-- «until» — служебное слово в SQL, лишний риск при разборе запроса.
CREATE TABLE IF NOT EXISTS channel_pins (
    channel_id BIGINT PRIMARY KEY,
    listing_id INT NOT NULL,
    message_id TEXT,
    header_mid TEXT,
    pinned_until TIMESTAMP NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_channel_pins_until ON channel_pins(pinned_until);
CREATE INDEX IF NOT EXISTS idx_channel_pins_listing ON channel_pins(listing_id);

-- Эфемерные плашки: id сообщений, которые надо удалить при следующем действии
-- пользователя. Живут в базе, потому что Redis на Amvera часто недоступен, а при
-- перезапуске контейнера память пустеет — и плашки оставались в чате навсегда.
CREATE TABLE IF NOT EXISTS service_messages (
    user_id BIGINT NOT NULL,
    mid TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT NOW(),
    PRIMARY KEY (user_id, mid)
);
CREATE INDEX IF NOT EXISTS idx_service_messages_user ON service_messages(user_id, created_at);

CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);CREATE INDEX IF NOT EXISTS idx_listings_category ON listings(category_id);
CREATE INDEX IF NOT EXISTS idx_listings_seller ON listings(seller_id);
CREATE INDEX IF NOT EXISTS idx_listing_channels_status ON listing_channels(status, channel_id);
CREATE INDEX IF NOT EXISTS idx_dialogs_buyer_listing ON dialogs(buyer_id, listing_id);
CREATE INDEX IF NOT EXISTS idx_categories_parent ON categories(parent_id);
CREATE INDEX IF NOT EXISTS idx_messages_dialog ON messages(dialog_id);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_channel ON audit_log(channel_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_mutes_until ON moderation_mutes(until);
CREATE UNIQUE INDEX IF NOT EXISTS uq_reports_listing_reporter ON reports(listing_id, reporter_id);
CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_external ON payments(external_id);
CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_placement_prices_channel ON channel_placement_prices(channel_id);
CREATE INDEX IF NOT EXISTS idx_channel_payouts_channel ON channel_payouts(channel_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_payment_channels_channel ON payment_channels(channel_id, payout_id);
-- Индекс по listings(is_promoted, promoted_until) создаётся отдельно, ПОСЛЕ миграции:
-- на существующей базе CREATE TABLE IF NOT EXISTS колонку promoted_until не добавляет,
-- и индекс по ней в этом блоке упал бы (column "promoted_until" does not exist).
"""


def init_db() -> None:
    """Создаёт пул соединений и инициализирует схему.

    При старте контейнера DNS-имя аддона БД может резолвиться не сразу,
    поэтому создание пула повторяется до 3 раз с нарастающей паузой.
    """
    global _pool
    logger.info("Инициализация пула соединений PostgreSQL...")
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            _pool = pool.ThreadedConnectionPool(
                minconn=1,
                maxconn=10,
                dsn=DATABASE_URL,
                connect_timeout=10,
                # Страховка: зависший запрос не занимает соединение бесконечно.
                options="-c statement_timeout=15000",
            )
            break
        except psycopg2.OperationalError as e:
            last_err = e
            logger.warning(
                "Попытка %d/3 подключиться к PostgreSQL не удалась: %s", attempt, e
            )
            if attempt < 3:
                time.sleep(2 * attempt)
    else:
        raise RuntimeError(
            "Не удалось подключиться к PostgreSQL после 3 попыток. "
            "Проверьте DATABASE_URL (формат postgresql://user:pass@host:5432/db) "
            "и что кластер БД запущен."
        ) from last_err
    conn = _pool.getconn()
    try:
        # RealDictCursor: строки читаются по имени колонки (information_schema и т. п.)
        with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
            cur.execute(SCHEMA_SQL)
            # Миграция: в MAX Bot API message_id — строка (Message.body.mid),
            # поэтому в старых БД колонку BIGINT переводим в TEXT.
            cur.execute(
                """
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'listing_channels'
                          AND column_name = 'message_id'
                          AND data_type IN ('bigint', 'integer', 'smallint', 'numeric')
                    ) THEN
                        ALTER TABLE listing_channels
                            ALTER COLUMN message_id TYPE TEXT
                            USING message_id::text;
                    END IF;
                END $$;
                """
            )
            # Метка «продавца предупредили о скором снятии объявления»
            cur.execute(
                "ALTER TABLE listings ADD COLUMN IF NOT EXISTS expiry_warned_at TIMESTAMP"
            )
            # Блокировка пользователя (бан продавца)
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_blocked BOOLEAN DEFAULT FALSE"
            )
            # Продвижение объявлений и реквизиты платежей
            cur.execute("ALTER TABLE listings ADD COLUMN IF NOT EXISTS promoted_until TIMESTAMP")
            # Когда продвижение включили: по этому времени выделенные объявления
            # стоят в каталоге в порядке очереди покупки, а не по дате создания
            cur.execute("ALTER TABLE listings ADD COLUMN IF NOT EXISTS promoted_at TIMESTAMP")
            cur.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS days INT DEFAULT 0")
            cur.execute(
                "ALTER TABLE payments ADD COLUMN IF NOT EXISTS provider VARCHAR(30) DEFAULT 'manual'"
            )
            cur.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS paid_at TIMESTAMP")
            # Фото: file_id был VARCHAR(255), а payload от MAX длиннее — вставка падала
            # с StringDataRightTruncation, и объявление уходило без фото
            cur.execute("ALTER TABLE listing_photos ALTER COLUMN file_id TYPE TEXT")
            # Ссылка на профиль продавца запоминается один раз и живёт в его карточке
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS profile_link TEXT")
            # Тип канала: публичный или приватный. Нужен, чтобы в админке было видно,
            # почему у канала нет публичной ссылки и кнопки «Вернуться в канал»
            cur.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS is_public BOOLEAN")
            # Свой текст шапки канала (NULL — стандартный) и mid шапки, чтобы
            # обновлять её по id, а не угадывать по первым словам текста
            cur.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS header_text TEXT")
            cur.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS header_mid TEXT")
            # mid живого экрана: после перезапуска бот правит прежнее сообщение,
            # а не присылает новое (иначе в чате копятся дубли меню)
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_msg_id TEXT"
            )
            # Контакт, полученный кнопкой «Поделиться контактом»: телефон показываем
            # только кнопкой «Позвонить», в тексте он не дублируется
            cur.execute(
                "ALTER TABLE listings ADD COLUMN IF NOT EXISTS "
                "contact_shared BOOLEAN DEFAULT FALSE"
            )
            # Ссылка на канал (GET /chats/{id} → link): нужна кнопке «Вернуться в канал»
            cur.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS link TEXT")
            # Нормализованный текст объявления для поиска: нижний регистр считается
            # в Python, потому что ILIKE в Postgres зависит от коллации и для кириллицы
            # не всегда складывает регистр (клавиатура Android пишет слово с большой)
            cur.execute(
                "ALTER TABLE listings ADD COLUMN IF NOT EXISTS search_text TEXT"
            )
            # Момент снятия объявления: по нему работает срок хранения содержания
            # (Политика обещает не больше 30 дней после снятия), см. purge_deleted_listings
            cur.execute("ALTER TABLE listings ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP")
            # Платное размещение в разделах канала: платёж должен знать, за что он —
            # за продвижение объявления или за размещение в конкретном канале
            cur.execute(
                "ALTER TABLE payments ADD COLUMN IF NOT EXISTS kind VARCHAR(20) DEFAULT 'promotion'"
            )
            cur.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS channel_id BIGINT")
            cur.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS category_id INT")
            cur.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS payout_id INT")
            # Кто одобрил объявление: публикация после оплаты должна сохранить автора
            cur.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS approved_by BIGINT")
            # Почта для чека: её человек оставляет на странице после оплаты (необязательно).
            # Без неё чек НПД отправить некуда — раньше адрес нигде не спрашивался.
            cur.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS email VARCHAR(100)")
            # Доля владельца канала в процентах от начислений (остальное — комиссия админа)
            cur.execute(
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS owner_share_percent INT DEFAULT 100"
            )
            # Налог, который админ удерживает из начислений ДО расчёта с владельцем.
            # Нужен, когда владелец канала работает неофициально: вся сумма приходит
            # админу, он платит НПД 6% со всех поступлений, поэтому доля владельца
            # считается от суммы за вычетом налога. 0 — владелец сам платит свои налоги.
            cur.execute(
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS owner_tax_percent INT DEFAULT 0"
            )
            cur.execute(
                "ALTER TABLE channel_payouts ADD COLUMN IF NOT EXISTS tax_percent INT DEFAULT 0"
            )
            # Согласие на обработку ПДн и принятие оферты — два раздельных действия
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_pd_at TIMESTAMP"
            )
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_offer_at TIMESTAMP"
            )
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_version VARCHAR(20)"
            )
            # Редакция документов — отдельно для каждого согласия: галочки должны
            # ставиться и сниматься независимо (требование владельца), а редакция
            # у согласия и у оферты может быть разной после обновления документов
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_pd_version VARCHAR(20)"
            )
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_offer_version VARCHAR(20)"
            )
            # Старые отметки: редакция была одна на двоих — переносим её в оба поля
            cur.execute(
                """
                UPDATE users SET
                    consent_pd_version = COALESCE(consent_pd_version, consent_version),
                    consent_offer_version = COALESCE(consent_offer_version, consent_version)
                WHERE consent_version IS NOT NULL
                  AND (consent_pd_version IS NULL OR consent_offer_version IS NULL)
                """
            )
            # Часовая сводка админу: можно выключить в настройках (по умолчанию включена)
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS hourly_summary BOOLEAN DEFAULT TRUE"
            )
            # Отметка об удалении персональных данных по требованию субъекта
            cur.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP"
            )
            # Индексы по колонкам из миграций — только здесь, после ALTER TABLE:
            # в SCHEMA_SQL их быть не может, иначе на существующей БД индекс
            # создаётся раньше, чем появится колонка.
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_listings_promoted
                ON listings(is_promoted, promoted_until)
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_payments_channel
                ON payments(channel_id, status)
                """
            )
            # Цена до 999 999 999,99 не влезает в DECIMAL(10,2): расширяем колонки,
            # где хранятся деньги. ALTER делаем только если точность меньше нужной.
            for table, column in (
                ("listings", "price"),
                ("payments", "amount"),
                ("channel_placement_prices", "price"),
                ("channel_payouts", "amount"),
            ):
                _widen_money_column(cur, table, column)
        conn.commit()
        logger.info("Схема БД инициализирована")
    except Exception:        # Без отката соединение вернётся в пул в прерванной транзакции.
        try:
            conn.rollback()
        except psycopg2.Error:
            logger.exception("Не удалось откатить неудачную инициализацию схемы")
        logger.exception("Не удалось инициализировать схему БД")
        raise
    finally:
        _pool.putconn(conn)

    _fill_search_text()
    _enable_trigrams()
    _fill_payment_channels()


def _row_value(row, name: str, index: int = 0):
    """Значение из строки курсора: и для словаря (RealDict), и для кортежа.

    В `init_db` курсор создаётся обычным (`conn.cursor()`), и `fetchone()` отдаёт
    кортеж. Именованный доступ там падал с AttributeError — ровно этим бот
    и не запускался после расширения денежных колонок.
    """
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[index]
    except (IndexError, TypeError):
        return None


def _widen_money_column(cur, table: str, column: str, precision: int = 14) -> None:
    """Расширяет DECIMAL-колонку до нужной точности, если она уже (идемпотентно).

    Сбой расширения не должен останавливать запуск бота: цена свыше старого лимита
    просто не сохранится с понятной ошибкой, а канал и модерация продолжат работать.
    """
    current = None
    try:
        cur.execute(
            """
            SELECT numeric_precision FROM information_schema.columns
            WHERE table_name = %s AND column_name = %s
            """,
            (table, column),
        )
        current = _row_value(cur.fetchone(), "numeric_precision")
    except Exception:
        logger.exception("Не удалось узнать точность %s.%s", table, column)
        return
    if current is not None and int(current) >= precision:
        return
    try:
        cur.execute(
            f"ALTER TABLE {table} ALTER COLUMN {column} TYPE DECIMAL({precision},2)"
        )
        logger.info("Колонка %s.%s расширена до DECIMAL(%s,2)", table, column, precision)
    except Exception:
        logger.exception(
            "Не удалось расширить %s.%s до DECIMAL(%s,2) — цены выше прежнего лимита "
            "не сохранятся, остальное работает",
            table, column, precision,
        )


def _fill_payment_channels() -> None:
    """Разносит уже подтверждённые платежи по каналам (для старых записей).

    `payment_channels` появилась позже: до неё размещение учитывалось по
    `payments.channel_id`, а выделение в начисления каналов не попадало вовсе.
    Здесь добиваем историю, чтобы учёт не показывал неполные суммы.
    """
    conn = None
    try:
        conn = _pool.getconn()
        with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT p.payment_id, p.listing_id, p.amount, p.kind,
                       p.channel_id, p.payout_id
                FROM payments p
                WHERE p.status = 'succeeded'
                  AND NOT EXISTS (
                      SELECT 1 FROM payment_channels pc WHERE pc.payment_id = p.payment_id
                  )
                """
            )
            rows = cur.fetchall()
            if not rows:
                return
            for row in rows:
                channels = (
                    [row["channel_id"]]
                    if row["channel_id"]
                    else [r["channel_id"] for r in _published_channels(cur, row["listing_id"])]
                )
                shares = split_amount(Decimal(str(row["amount"] or 0)), len(channels))
                for channel_id, share in zip(channels, shares):
                    cur.execute(
                        """
                        INSERT INTO payment_channels
                            (payment_id, channel_id, amount, payout_id)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (payment_id, channel_id) DO NOTHING
                        """,
                        (row["payment_id"], channel_id, share, row["payout_id"]),
                    )
        conn.commit()
        logger.info("Разнесение старых платежей по каналам: %s записей", len(rows))
    except Exception:
        if conn:
            try:
                conn.rollback()
            except psycopg2.Error:
                logger.exception("Не удалось откатить разноску платежей по каналам")
        logger.exception("Не удалось разнести старые платежи по каналам")
    finally:
        if conn:
            _pool.putconn(conn)


def _published_channels(cur, listing_id) -> list[dict]:
    """Каналы, где объявление опубликовано (внутри уже открытого курсора)."""
    cur.execute(
        """
        SELECT channel_id FROM listing_channels
        WHERE listing_id = %s AND status = 'active'
        ORDER BY channel_id
        """,
        (listing_id,),
    )
    return cur.fetchall()


def _fill_search_text() -> None:
    """Заполняет listings.search_text для объявлений, созданных до этой колонки.

    Регистр складываем в Python: `lower()` в Postgres зависит от коллации, а Python
    гарантированно приводит кириллицу к нижнему регистру.
    """
    conn = None
    try:
        conn = _pool.getconn()
        with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT listing_id, title, description FROM listings "
                "WHERE search_text IS NULL"
            )
            rows = cur.fetchall()
            if not rows:
                return
            data = [
                (
                    f"{row['title'] or ''} {row['description'] or ''}".strip().lower(),
                    row["listing_id"],
                )
                for row in rows
            ]
            cur.executemany(
                "UPDATE listings SET search_text = %s WHERE listing_id = %s", data
            )
        conn.commit()
        logger.info("Нормализованный текст поиска заполнен: %s объявлений", len(rows))
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except psycopg2.Error:
                logger.debug("Не удалось откатить заполнение search_text")
        logger.exception("Не удалось заполнить search_text")
    finally:
        if conn is not None:
            _pool.putconn(conn)


def _enable_trigrams() -> None:
    """Включает pg_trgm и GIN-индексы для поиска по словам.

    Без триграмм `ILIKE '%слово%'` не может использовать индекс, а с ними поиск
    ускоряется и появляется устойчивость к опечаткам (`similarity()`).
    Нужны права на CREATE EXTENSION: если их нет (managed-Postgres с ограничениями),
    бот продолжает работать на обычном ILIKE, а в лог уходит предупреждение.
    """
    conn = None
    try:
        conn = _pool.getconn()
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_listings_search_trgm "
                "ON listings USING gin (search_text gin_trgm_ops)"
            )
        conn.commit()
        logger.info("pg_trgm включён: поиск по словам использует триграммные индексы")
    except Exception:
        # Отдельная транзакция: неудачный CREATE EXTENSION не должен ломать схему
        if conn is not None:
            try:
                conn.rollback()
            except psycopg2.Error:
                logger.debug("Не удалось откатить попытку включить pg_trgm")
        logger.warning(
            "pg_trgm недоступен — поиск работает без триграмм "
            "(нужны права на CREATE EXTENSION)"
        )
    finally:
        if conn is not None:
            _pool.putconn(conn)


def get_conn():
    """Возвращает живое соединение из пула.

    Если база недавно отвечала ошибкой соединения, сразу бросаем `DBUnavailable`:
    иначе каждый пользователь ждёт таймаут и получает «телепорт» между экранами.
    """
    if not db_available():
        raise DBUnavailable("база данных недоступна")
    if _pool is None:
        raise RuntimeError("Пул соединений не инициализирован. Вызовите init_db().")
    try:
        conn = _pool.getconn()
        if conn.closed:
            # Соединение закрыто сервером (рестарт БД, простой) — заменяем на новое.
            _pool.putconn(conn, close=True)
            conn = _pool.getconn()
        mark_db_available()
        return conn
    except psycopg2.OperationalError as exc:
        mark_db_unavailable(exc)
        raise


def release_conn(conn, broken: bool = False) -> None:
    """Возвращает соединение в пул. Битое — закрывает, а не переиспользует."""
    if _pool is not None:
        _pool.putconn(conn, close=broken)


class db_cursor:
    """
    Контекстный менеджер для работы с БД.
    Автоматически делает commit (или rollback при исключении).
    Пример:
        with db_cursor() as cur:
            cur.execute("SELECT 1")
            row = cur.fetchone()
    """
    def __enter__(self):
        self.conn = get_conn()
        self.cur = self.conn.cursor(cursor_factory=extras.RealDictCursor)
        return self.cur

    def __exit__(self, exc_type, exc_val, exc_tb):
        broken = False
        try:
            if exc_type is None:
                try:
                    self.conn.commit()
                    mark_db_available()
                except psycopg2.OperationalError as exc:
                    # Соединение разорвалось посреди работы (SSL EOF, рестарт БД)
                    broken = True
                    mark_db_unavailable(exc)
                    logger.exception("Не удалось зафиксировать транзакцию")
                    raise
                except psycopg2.Error:
                    broken = True
                    logger.exception("Не удалось зафиксировать транзакцию")
                    raise
            else:
                try:
                    self.conn.rollback()
                except psycopg2.Error:
                    # Ошибку отката не подменяем исходным исключением — только логируем.
                    broken = True
                    logger.exception("Не удалось откатить транзакцию")
        finally:
            try:
                self.cur.close()
            except psycopg2.Error:
                broken = True
            release_conn(self.conn, broken=broken)