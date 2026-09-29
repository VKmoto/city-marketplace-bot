"""Пул соединений PostgreSQL + инициализация схемы."""
import logging
from psycopg2 import pool, extras
from config import DATABASE_URL

logger = logging.getLogger("bot.db")
_pool: pool.ThreadedConnectionPool | None = None

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id BIGINT PRIMARY KEY,
    username VARCHAR(255),
    role VARCHAR(20) DEFAULT 'user',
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
    cooperation_ended_at TIMESTAMP,
    cooperation_ended_by BIGINT REFERENCES users(user_id),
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
    created_at TIMESTAMP DEFAULT NOW(),
    moderated_at TIMESTAMP,
    moderated_by BIGINT REFERENCES users(user_id)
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
    file_id VARCHAR(255),
    sort_order INT DEFAULT 0
);

CREATE TABLE IF NOT EXISTS payments (
    payment_id SERIAL PRIMARY KEY,
    listing_id INT REFERENCES listings(listing_id),
    user_id BIGINT REFERENCES users(user_id),
    amount DECIMAL(10,2),
    status VARCHAR(20) DEFAULT 'pending',
    external_id VARCHAR(255),
    created_at TIMESTAMP DEFAULT NOW()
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

CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);
CREATE INDEX IF NOT EXISTS idx_listings_category ON listings(category_id);
CREATE INDEX IF NOT EXISTS idx_listings_seller ON listings(seller_id);
CREATE INDEX IF NOT EXISTS idx_listing_channels_status ON listing_channels(status, channel_id);
CREATE INDEX IF NOT EXISTS idx_dialogs_buyer_listing ON dialogs(buyer_id, listing_id);
CREATE INDEX IF NOT EXISTS idx_categories_parent ON categories(parent_id);
CREATE INDEX IF NOT EXISTS idx_messages_dialog ON messages(dialog_id);
"""


def init_db() -> None:
    """Создаёт пул соединений и инициализирует схему."""
    global _pool
    logger.info("Инициализация пула соединений PostgreSQL...")
    _pool = pool.ThreadedConnectionPool(minconn=1, maxconn=10, dsn=DATABASE_URL)
    conn = _pool.getconn()
    try:
        with conn.cursor() as cur:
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
        conn.commit()
        logger.info("Схема БД инициализирована")
    finally:
        _pool.putconn(conn)


def get_conn():
    """Возвращает соединение из пула."""
    if _pool is None:
        raise RuntimeError("Пул соединений не инициализирован. Вызовите init_db().")
    return _pool.getconn()


def release_conn(conn) -> None:
    """Возвращает соединение в пул."""
    if _pool is not None:
        _pool.putconn(conn)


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
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self.cur.close()
            release_conn(self.conn)