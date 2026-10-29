"""Функции работы с БД. Все запросы параметризованы (защита от SQL-инъекций)."""
import json
import logging
import uuid
from decimal import Decimal
from typing import Optional

from utils.money import split_amount
from utils.validation import likeword
from database import db_cursor
from config import MAX_LISTINGS_PER_SELLER, LISTING_AUTODELETE_DAYS

logger = logging.getLogger("bot.models")


# ==================== Пользователи ====================

def upsert_user(user_id: int, username: Optional[str] = None) -> None:
    """Создаёт пользователя или обновляет имя. Пустое имя не затирает известное.

    Мини-приложение вызывает это без ника (в initData он не всегда есть), и раньше
    `username = NULL` стирал имя, которое бот уже сохранил, — ломались ссылки
    «написать продавцу».
    """
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (user_id, username) VALUES (%s, %s)
            ON CONFLICT (user_id) DO UPDATE
                SET username = COALESCE(EXCLUDED.username, users.username)
            """,
            (user_id, username),
        )


def get_user(user_id: int) -> Optional[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM users WHERE user_id = %s", (user_id,))
        return cur.fetchone()


# ==================== Согласие на обработку ПДн и удаление данных ====================

def set_user_consent(user_id: int, kind: str, version: str) -> None:
    """Фиксирует согласие: `kind='pd'` — обработка ПДн, `kind='offer'` — оферта.

    Это два разных действия (требование ч. 1 ст. 9 152-ФЗ с 01.09.2025), поэтому
    и отметки в БД две: дата и время каждого нажатия — доказательство получения.
    """
    column = "consent_pd_at" if kind == "pd" else "consent_offer_at"
    version_column = "consent_pd_version" if kind == "pd" else "consent_offer_version"
    with db_cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO users (user_id, {column}, {version_column}, consent_version)
            VALUES (%s, NOW(), %s, %s)
            ON CONFLICT (user_id) DO UPDATE
                SET {column} = NOW(),
                    {version_column} = EXCLUDED.{version_column},
                    consent_version = EXCLUDED.consent_version
            """,
            (user_id, version, version),
        )


def set_user_consents(user_id: int, kinds: list, version: str) -> None:
    """Пишет обе отметки согласия **одним** запросом.

    Зачем: мини-приложение показывает две галочки и подтверждает их разом. Когда
    это были два параллельных запроса, каждый успевал прочитать состояние до
    коммита другого, ответ приходил с `consent: false`, и человек видел «не удалось
    сохранить» — со второго раза получалось. Один запрос убирает гонку.
    """
    pd = "pd" in kinds
    offer = "offer" in kinds
    if not pd and not offer:
        return
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (user_id, consent_pd_at, consent_pd_version,
                               consent_offer_at, consent_offer_version, consent_version)
            VALUES (
                %s,
                CASE WHEN %s THEN NOW() END,
                CASE WHEN %s THEN %s END,
                CASE WHEN %s THEN NOW() END,
                CASE WHEN %s THEN %s END,
                %s
            )
            ON CONFLICT (user_id) DO UPDATE SET
                consent_pd_at = CASE WHEN %s THEN NOW()
                                     ELSE users.consent_pd_at END,
                consent_pd_version = CASE WHEN %s THEN EXCLUDED.consent_pd_version
                                          ELSE users.consent_pd_version END,
                consent_offer_at = CASE WHEN %s THEN NOW()
                                        ELSE users.consent_offer_at END,
                consent_offer_version = CASE WHEN %s THEN EXCLUDED.consent_offer_version
                                             ELSE users.consent_offer_version END,
                consent_version = CASE WHEN %s THEN EXCLUDED.consent_version
                                       ELSE users.consent_version END
            """,
            (
                user_id,
                pd, pd, version,
                offer, offer, version,
                version,
                pd, pd,
                offer, offer,
                pd or offer,
            ),
        )


def clear_user_consent(user_id: int, kind: str) -> None:
    """Снимает отметку согласия — человек снял галочку, то есть отозвал согласие.

    Отзыв обязателен по закону (ч. 2 ст. 9 152-ФЗ), поэтому галочка должна сниматься
    так же просто, как ставится, и в любой момент, пока человек на первом экране.
    Редакция снимается вместе с отметкой: иначе после повторной постановки галочки
    осталась бы старая редакция.
    """
    column = "consent_pd_at" if kind == "pd" else "consent_offer_at"
    version_column = "consent_pd_version" if kind == "pd" else "consent_offer_version"
    with db_cursor() as cur:
        cur.execute(
            f"UPDATE users SET {column} = NULL, {version_column} = NULL WHERE user_id = %s",
            (user_id,),
        )


def get_user_consents(user_id: int) -> dict:
    """Что уже принято: даты и редакции согласия на ПДн и оферты, отметка удаления."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT consent_pd_at, consent_offer_at,
                   consent_version, consent_pd_version, consent_offer_version,
                   deleted_at, username
            FROM users WHERE user_id = %s
            """,
            (user_id,),
        )
        return cur.fetchone() or {}


def get_hourly_summary(user_id: int) -> bool:
    """Включена ли у человека часовая сводка (по умолчанию включена)."""
    with db_cursor() as cur:
        cur.execute("SELECT hourly_summary FROM users WHERE user_id = %s", (user_id,))
        row = cur.fetchone() or {}
    value = row.get("hourly_summary")
    return True if value is None else bool(value)


def set_hourly_summary(user_id: int, enabled: bool) -> None:
    """Включает или выключает часовую сводку (настройка переживает перезапуск)."""
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (user_id, hourly_summary) VALUES (%s, %s)
            ON CONFLICT (user_id) DO UPDATE SET hourly_summary = EXCLUDED.hourly_summary
            """,
            (user_id, bool(enabled)),
        )


def has_full_consent(user_id: int, version: str) -> bool:
    """Можно ли пускать человека в бот: нужны оба действия и актуальная редакция.

    Редакция проверяется для каждой отметки отдельно: согласие и оферта — два разных
    действия, и одно из них могло быть подтверждено раньше обновления документов.
    """
    row = get_user_consents(user_id)
    pd_version = str(row.get("consent_pd_version") or row.get("consent_version") or "")
    offer_version = str(
        row.get("consent_offer_version") or row.get("consent_version") or ""
    )
    return bool(
        row.get("consent_pd_at")
        and row.get("consent_offer_at")
        and pd_version >= version
        and offer_version >= version
    )


def delete_user_data(user_id: int) -> dict:
    """Удаляет персональные данные пользователя по его требованию.

    Уничтожаются: ник и ссылка на профиль, содержание объявлений и фото, переписка
    с ботом, отметки о согласии. Остаются только технический идентификатор, отметка
    об удалении и блокировка (если была) — чтобы нельзя было обойти запрет на
    повторное размещение; это описано в Политике (п. 9.3).
    """
    with db_cursor() as cur:
        cur.execute(
            """
            DELETE FROM messages
            WHERE sender_id = %s
               OR dialog_id IN (
                    SELECT dialog_id FROM dialogs
                    WHERE buyer_id = %s OR seller_id = %s
               )
            """,
            (user_id, user_id, user_id),
        )
        deleted_messages = cur.rowcount or 0
        cur.execute(
            "DELETE FROM dialogs WHERE buyer_id = %s OR seller_id = %s",
            (user_id, user_id),
        )
        deleted_dialogs = cur.rowcount or 0
        cur.execute(
            """
            DELETE FROM listing_photos
            WHERE listing_id IN (SELECT listing_id FROM listings WHERE seller_id = %s)
            """,
            (user_id,),
        )
        deleted_photos = cur.rowcount or 0
        cur.execute(
            """
            UPDATE listings
            SET status = 'deleted', deleted_at = NOW(), title = '[удалено]',
                description = NULL, contact_info = '', search_text = NULL,
                is_promoted = FALSE, promoted_until = NULL
            WHERE seller_id = %s AND status <> 'deleted'
            """,
            (user_id,),
        )
        deleted_listings = cur.rowcount or 0
        cur.execute(
            """
            UPDATE listing_channels SET status = 'deleted', message_id = NULL
            WHERE listing_id IN (SELECT listing_id FROM listings WHERE seller_id = %s)
            """,
            (user_id,),
        )
        cur.execute(
            "UPDATE reports SET comment = NULL WHERE reporter_id = %s", (user_id,)
        )
        cur.execute(
            """
            UPDATE users
            SET username = NULL, profile_link = NULL, consent_pd_at = NULL,
                consent_offer_at = NULL, deleted_at = NOW()
            WHERE user_id = %s
            """,
            (user_id,),
        )
    logger.info(
        "Удалены персональные данные пользователя %s: объявлений %s, фото %s, "
        "диалогов %s, сообщений %s",
        user_id, deleted_listings, deleted_photos, deleted_dialogs, deleted_messages,
    )
    return {
        "listings": deleted_listings,
        "photos": deleted_photos,
        "dialogs": deleted_dialogs,
        "messages": deleted_messages,
    }


def list_recent_users(limit: int = 10) -> list[dict]:
    """Последние подключившиеся: кто первым написал боту.

    Нужно, чтобы владельца канала можно было выбрать из списка: в MAX у людей нет
    ника, а user_id в личке не посмотреть — вводить его руками почти невозможно.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT user_id, username, created_at FROM users
            ORDER BY created_at DESC, user_id DESC
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def count_users() -> int:
    with db_cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM users")
        row = cur.fetchone() or {}
        return int(row.get("cnt") or 0)


def set_user_profile_link(user_id: int, link: str) -> None:
    """Запоминает ссылку на профиль продавца — из неё делается кнопка «Написать»."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE users SET profile_link = %s WHERE user_id = %s", (link, user_id)
        )


def get_user_profile_link(user_id: int) -> str:
    with db_cursor() as cur:
        cur.execute("SELECT profile_link FROM users WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
    return (row or {}).get("profile_link") or ""


def set_user_last_msg(user_id: int, msg_id: str) -> None:
    """Запоминает mid живого экрана в базе — переживает перезапуск приложения."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE users SET last_msg_id = %s WHERE user_id = %s", (msg_id, user_id)
        )


def get_user_last_msg(user_id: int) -> str:
    with db_cursor() as cur:
        cur.execute("SELECT last_msg_id FROM users WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
    return (row or {}).get("last_msg_id") or ""


def resolve_user_reference(value: str) -> Optional[int]:
    """Принимает «123», «@username» или «username» и возвращает user_id из базы.

    Нужно, чтобы админу не приходилось просить у людей числовой id: достаточно
    @username, если человек уже писал боту (его id сохраняется сам).
    """
    raw = (value or "").strip().lstrip("@")
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    with db_cursor() as cur:
        cur.execute(
            "SELECT user_id FROM users WHERE lower(username) = lower(%s) LIMIT 1",
            (raw,),
        )
        row = cur.fetchone()
        return row["user_id"] if row else None


def set_user_role(user_id: int, role: str) -> None:
    with db_cursor() as cur:
        cur.execute("UPDATE users SET role = %s WHERE user_id = %s", (role, user_id))


def is_admin(user_id: int) -> bool:
    user = get_user(user_id)
    return bool(user and user["role"] == "admin")


def is_moderator_of(user_id: int, channel_id: int) -> bool:
    """Может ли пользователь модерировать канал: он владелец канала или назначенный модератор."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM channels c
            WHERE c.channel_id = %s
              AND (
                    c.owner_user_id = %s
                 OR EXISTS (
                        SELECT 1 FROM moderators m
                        WHERE m.channel_id = c.channel_id AND m.user_id = %s
                    )
              )
            """,
            (channel_id, user_id, user_id),
        )
        return cur.fetchone() is not None


def is_channel_owner(user_id: int, channel_id: int) -> bool:
    """Владелец ли этот пользователь у канала (владельцу доступны все функции модератора)."""
    with db_cursor() as cur:
        cur.execute(
            "SELECT 1 FROM channels WHERE channel_id = %s AND owner_user_id = %s",
            (channel_id, user_id),
        )
        return cur.fetchone() is not None


# ==================== Каналы ====================

def add_channel(channel_id: int, title: str, city: str, owner_user_id: Optional[int] = None) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO channels (channel_id, title, city, owner_user_id)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (channel_id) DO UPDATE
                SET title = EXCLUDED.title,
                    city = EXCLUDED.city,
                    owner_user_id = COALESCE(EXCLUDED.owner_user_id, channels.owner_user_id)
            """,
            (channel_id, title, city, owner_user_id),
        )


def set_channel_owner(channel_id: int, owner_user_id: Optional[int]) -> None:
    """Назначает (или снимает, если None) владельца канала."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET owner_user_id = %s WHERE channel_id = %s",
            (owner_user_id, channel_id),
        )


def get_active_channels() -> list[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM channels WHERE is_active = TRUE ORDER BY city")
        return cur.fetchall()


def get_channel(channel_id: int) -> Optional[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM channels WHERE channel_id = %s", (channel_id,))
        return cur.fetchone()


def set_channel_paused(channel_id: int, paused: bool, reason: Optional[str] = None) -> None:
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET is_paused = %s, pause_reason = %s WHERE channel_id = %s",
            (paused, reason, channel_id),
        )


def end_channel_cooperation(channel_id: int, by_user_id: int) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE channels
            SET is_active = FALSE,
                cooperation_ended_at = NOW(),
                cooperation_ended_by = %s
            WHERE channel_id = %s
            """,
            (by_user_id, channel_id),
        )


# ==================== Модераторы ====================

def assign_moderator(user_id: int, channel_id: int) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO moderators (user_id, channel_id) VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            (user_id, channel_id),
        )


def remove_moderator(user_id: int, channel_id: int) -> bool:
    """Снимает модератора с канала.

    False — если пользователь является владельцем канала: владельца снять нельзя,
    у него доступ к каналу по определению.
    """
    with db_cursor() as cur:
        cur.execute(
            "SELECT 1 FROM channels WHERE channel_id = %s AND owner_user_id = %s",
            (channel_id, user_id),
        )
        if cur.fetchone():
            return False
        cur.execute(
            "DELETE FROM moderators WHERE user_id = %s AND channel_id = %s",
            (user_id, channel_id),
        )
        return True


def get_channel_moderators(channel_id: int) -> dict:
    """Владелец и назначенные модераторы канала."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT c.owner_user_id, ou.username AS owner_username
            FROM channels c
            LEFT JOIN users ou ON ou.user_id = c.owner_user_id
            WHERE c.channel_id = %s
            """,
            (channel_id,),
        )
        owner = cur.fetchone() or {}
        cur.execute(
            """
            SELECT m.user_id, u.username
            FROM moderators m
            LEFT JOIN users u ON u.user_id = m.user_id
            WHERE m.channel_id = %s
            ORDER BY m.assigned_at
            """,
            (channel_id,),
        )
        return {
            "owner_user_id": owner.get("owner_user_id"),
            "owner_username": owner.get("owner_username"),
            "moderators": cur.fetchall(),
        }


def list_moderators() -> list[dict]:
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT m.user_id, u.username, m.channel_id, c.title AS channel_title
            FROM moderators m
            LEFT JOIN users u ON u.user_id = m.user_id
            LEFT JOIN channels c ON c.channel_id = m.channel_id
            ORDER BY m.assigned_at DESC
            """
        )
        return cur.fetchall()


# ==================== Категории ====================

def get_root_categories() -> list[dict]:
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM categories WHERE parent_id IS NULL ORDER BY sort_order, category_id"
        )
        return cur.fetchall()


def get_subcategories(parent_id: int) -> list[dict]:
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM categories WHERE parent_id = %s ORDER BY sort_order, category_id",
            (parent_id,),
        )
        return cur.fetchall()


def get_category(category_id: int) -> Optional[dict]:
    """Одна категория по id (None, если её нет)."""
    with db_cursor() as cur:
        cur.execute("SELECT * FROM categories WHERE category_id = %s", (category_id,))
        return cur.fetchone()


def get_category_path(category_id: int) -> list[dict]:
    """Цепочка от корня до узла включительно.

    Нужна для «хлебных крошек» и для уровня вложенности: len(path) — это уровень,
    считая с 1. Дерево произвольной глубины, поэтому используется рекурсивный CTE.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            WITH RECURSIVE up AS (
                SELECT category_id, name, emoji, parent_id, 0 AS depth
                  FROM categories
                 WHERE category_id = %s
                UNION ALL
                SELECT c.category_id, c.name, c.emoji, c.parent_id, up.depth + 1
                  FROM categories c
                  JOIN up ON c.category_id = up.parent_id
            )
            SELECT category_id, name, emoji, parent_id
              FROM up
             ORDER BY depth DESC
            """,
            (category_id,),
        )
        return cur.fetchall()


def get_category_descendants(category_id: int) -> list[int]:
    """Узел и все его потомки любой глубины — для фильтра «всё в разделе»."""
    with db_cursor() as cur:
        cur.execute(
            """
            WITH RECURSIVE down AS (
                SELECT category_id FROM categories WHERE category_id = %s
                UNION ALL
                SELECT c.category_id
                  FROM categories c
                  JOIN down ON c.parent_id = down.category_id
            )
            SELECT category_id FROM down
            """,
            (category_id,),
        )
        return [row["category_id"] for row in cur.fetchall()]


def add_category(name: str, emoji: Optional[str] = None, parent_id: Optional[int] = None) -> int:
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO categories (name, emoji, parent_id) VALUES (%s, %s, %s) RETURNING category_id",
            (name, emoji, parent_id),
        )
        return cur.fetchone()["category_id"]


def rename_category(category_id: int, new_name: str) -> None:
    with db_cursor() as cur:
        cur.execute("UPDATE categories SET name = %s WHERE category_id = %s", (new_name, category_id))


def category_has_listings(category_id: int) -> bool:
    with db_cursor() as cur:
        cur.execute("SELECT 1 FROM listings WHERE category_id = %s LIMIT 1", (category_id,))
        return cur.fetchone() is not None


def delete_category(category_id: int) -> bool:
    """Удаляет категорию, только если в ней нет объявлений."""
    if category_has_listings(category_id):
        return False
    with db_cursor() as cur:
        cur.execute("DELETE FROM categories WHERE category_id = %s", (category_id,))
        return True


# ==================== Объявления ====================

def count_active_listings(seller_id: int) -> int:
    with db_cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS c FROM listings WHERE seller_id = %s AND status NOT IN ('deleted', 'sold', 'rejected')",
            (seller_id,),
        )
        return cur.fetchone()["c"]


def can_create_listing(seller_id: int) -> bool:
    return count_active_listings(seller_id) < MAX_LISTINGS_PER_SELLER


def create_listing(
    seller_id: int,
    category_id: int,
    title: str,
    description: Optional[str],
    price: Optional[float],
    contact_info: str,
    contact_shared: bool = False,
) -> int:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO listings
                (seller_id, category_id, title, description, price, contact_info,
                 contact_shared, search_text, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending')
            RETURNING listing_id
            """,
            (seller_id, category_id, title, description, price, contact_info,
             bool(contact_shared), search_blob(title, description)),
        )
        return cur.fetchone()["listing_id"]


def attach_listing_to_channel(listing_id: int, channel_id: int) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO listing_channels (listing_id, channel_id, status)
            VALUES (%s, %s, 'pending')
            ON CONFLICT (listing_id, channel_id) DO NOTHING
            """,
            (listing_id, channel_id),
        )


def add_listing_photo(listing_id: int, payload, sort_order: int) -> None:
    """payload — строковый token либо словарь payload от API (хранится как JSON)."""
    value = json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else str(payload)
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO listing_photos (listing_id, file_id, sort_order) VALUES (%s, %s, %s)",
            (listing_id, value, sort_order),
        )


def get_listing_photos(listing_id: int) -> list:
    """Возвращает список payload'ов (строки-токены или словари)."""
    with db_cursor() as cur:
        cur.execute(
            "SELECT file_id FROM listing_photos WHERE listing_id = %s ORDER BY sort_order",
            (listing_id,),
        )
        rows = cur.fetchall()
    result = []
    for r in rows:
        raw = r["file_id"]
        if isinstance(raw, str) and raw.startswith("{"):
            try:
                result.append(json.loads(raw))
                continue
            except (TypeError, ValueError):
                pass
        result.append(raw)
    return result


def get_channel_message_ids(listing_id: int) -> list[str]:
    """message_id постов объявления в каналах (для последующего удаления)."""
    with db_cursor() as cur:
        cur.execute(
            "SELECT message_id FROM listing_channels WHERE listing_id = %s AND message_id IS NOT NULL",
            (listing_id,),
        )
        return [str(r["message_id"]) for r in cur.fetchall()]


def get_listing(listing_id: int) -> Optional[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM listings WHERE listing_id = %s", (listing_id,))
        return cur.fetchone()


def set_listing_message_id(listing_id: int, channel_id: int, message_id: str) -> None:
    """message_id — строка Message.body.mid (в MAX это не число)."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE listing_channels SET message_id = %s WHERE listing_id = %s AND channel_id = %s",
            (message_id, listing_id, channel_id),
        )


def _recompute_listing_status(cur, listing_id: int) -> None:
    """Пересчитывает статус объявления по статусам его каналов.

    Одно объявление публикуется в несколько городов, поэтому одобрение в одном
    канале не должно «перебивать» отказ в другом. Статусы sold/deleted выставлены
    продавцом вручную и не перезаписываются.
    """
    cur.execute(
        """
        UPDATE listings SET status = CASE
            WHEN EXISTS (
                SELECT 1 FROM listing_channels
                WHERE listing_id = %s AND status = 'active'
            ) THEN 'active'
            WHEN EXISTS (
                SELECT 1 FROM listing_channels
                WHERE listing_id = %s AND status = 'pending'
            ) THEN 'pending'
            WHEN EXISTS (
                SELECT 1 FROM listing_channels
                WHERE listing_id = %s AND status = 'paused'
            ) THEN 'paused'
            WHEN EXISTS (
                SELECT 1 FROM listing_channels
                WHERE listing_id = %s AND status = 'rejected'
            ) THEN 'rejected'
            ELSE status
        END
        WHERE listing_id = %s AND status NOT IN ('sold', 'deleted')
        """,
        (listing_id, listing_id, listing_id, listing_id, listing_id),
    )


def claim_listing_for_channel(listing_id: int, channel_id: int) -> bool:
    """Атомарно «занимает» объявление под публикацию в канале.

    True — строка была в статусе pending и теперь публикуется;
    False — её уже одобрили/отклонили (повторное нажатие кнопки или ретрай MAX).
    За счёт этого одобрение идемпотентно: пост в канал уходит ровно один раз.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels SET status = 'publishing'
            WHERE listing_id = %s AND channel_id = %s AND status = 'pending'
            RETURNING listing_id
            """,
            (listing_id, channel_id),
        )
        return cur.fetchone() is not None


def release_listing_claim(listing_id: int, channel_id: int) -> None:
    """Возвращает объявление в очередь модерации, если публикация не удалась."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels SET status = 'pending'
            WHERE listing_id = %s AND channel_id = %s AND status = 'publishing'
            """,
            (listing_id, channel_id),
        )


def set_channel_link(channel_id: int, link: str, is_public: Optional[bool] = None) -> None:
    """Запоминает ссылку канала и, если известно, публичный он или приватный.

    Ссылка нужна кнопке «Вернуться в канал». У приватного канала это ссылка-
    приглашение: владелец может её перевыпустить, поэтому вызывающий код
    обновляет ссылку при каждом старте, а не только когда пусто.
    """
    if not link:
        # Ссылку не получили, но тип узнать успели — сохраним хотя бы его
        if is_public is not None:
            with db_cursor() as cur:
                cur.execute(
                    "UPDATE channels SET is_public = %s WHERE channel_id = %s",
                    (is_public, channel_id),
                )
        return
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET link = %s, is_public = COALESCE(%s, is_public) "
            "WHERE channel_id = %s",
            (link, is_public, channel_id),
        )


def send_listing_to_moderation(listing_id: int) -> None:
    """Возвращает изменённое объявление в очередь модерации во всех его каналах.

    Правка опубликованного объявления не применяется сразу: сначала модератор должен
    увидеть новый текст (цена, описание и контакт могут измениться как угодно).
    `awaiting_payment` тоже возвращается в очередь: текст изменился, а оплачен он не был.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels
            SET status = 'pending', message_id = NULL
            WHERE listing_id = %s AND status IN ('active', 'pending', 'awaiting_payment')
            """,
            (listing_id,),
        )
        cur.execute(
            "UPDATE listings SET status = 'pending' WHERE listing_id = %s", (listing_id,)
        )


def approve_listing_in_channel(listing_id: int, channel_id: int, moderator_id: int) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels SET status = 'active'
            WHERE listing_id = %s AND channel_id = %s
            """,
            (listing_id, channel_id),
        )
        cur.execute(
            """
            UPDATE listings SET moderated_at = NOW(), moderated_by = %s
            WHERE listing_id = %s
            """,
            (moderator_id, listing_id),
        )
        _recompute_listing_status(cur, listing_id)


def reject_listing_in_channel(listing_id: int, channel_id: int, reason: str, moderator_id: int) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels SET status = 'rejected', rejection_reason = %s
            WHERE listing_id = %s AND channel_id = %s
            """,
            (reason, listing_id, channel_id),
        )
        cur.execute(
            """
            UPDATE listings SET moderated_at = NOW(), moderated_by = %s
            WHERE listing_id = %s
            """,
            (moderator_id, listing_id),
        )
        # Отказ в одном городе не отклоняет объявление целиком:
        # итоговый статус считается по всем каналам.
        _recompute_listing_status(cur, listing_id)


def mark_listing_sold(listing_id: int) -> None:
    with db_cursor() as cur:
        cur.execute("UPDATE listings SET status = 'sold' WHERE listing_id = %s", (listing_id,))
        cur.execute("UPDATE listing_channels SET status = 'sold' WHERE listing_id = %s", (listing_id,))


def delete_listing(listing_id: int) -> None:
    """Снимает объявление. Содержание остаётся до срока хранения (30 дней)."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE listings SET status = 'deleted', deleted_at = NOW() "
            "WHERE listing_id = %s AND status <> 'deleted'",
            (listing_id,),
        )
        cur.execute("UPDATE listing_channels SET status = 'deleted' WHERE listing_id = %s", (listing_id,))


def update_listing_field(listing_id: int, field: str, value) -> None:
    """Обновляет одно поле объявления.

    Имя колонки подставляется в SQL, поэтому разрешён только белый список полей —
    иначе сюда можно было бы протащить произвольный SQL.
    """
    allowed = ("title", "price", "description", "contact_info", "category_id")
    if field not in allowed:
        raise ValueError(f"Недопустимое поле объявления: {field}")
    with db_cursor() as cur:
        cur.execute(f"UPDATE listings SET {field} = %s WHERE listing_id = %s", (value, listing_id))
        if field in ("title", "description"):
            # Нормализованный текст поиска пересобираем из актуальных полей
            cur.execute(
                "SELECT title, description FROM listings WHERE listing_id = %s",
                (listing_id,),
            )
            row = cur.fetchone() or {}
            cur.execute(
                "UPDATE listings SET search_text = %s WHERE listing_id = %s",
                (search_blob(row.get("title"), row.get("description")), listing_id),
            )


def get_published_posts(limit: int = 1000) -> list[dict]:
    """Опубликованные посты: объявление, канал и id сообщения.

    Нужно для пересборки кнопок: клавиатура — часть сообщения, поэтому старые посты
    приходится переписывать после смены набора кнопок.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT lc.listing_id, lc.channel_id, lc.message_id
            FROM listing_channels lc
            JOIN listings l ON l.listing_id = lc.listing_id
            WHERE lc.status = 'active'
              AND lc.message_id IS NOT NULL
              AND l.status = 'active'
            ORDER BY lc.listing_id, lc.channel_id
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def get_listing_mids(listing_ids: list[int]) -> dict:
    """id опубликованных постов по объявлениям: {listing_id: [mid, ...]}.

    Нужно мини-приложению, чтобы запросить у MAX актуальные ссылки на фотографии:
    они временные, поэтому берутся из сообщений каждый раз заново.
    """
    if not listing_ids:
        return {}
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT listing_id, message_id
            FROM listing_channels
            WHERE listing_id = ANY(%s) AND message_id IS NOT NULL
            """,
            (list(listing_ids),),
        )
        result: dict = {}
        for row in cur.fetchall():
            result.setdefault(row["listing_id"], []).append(row["message_id"])
        return result


def get_listing_post_targets(listing_id: int) -> list[dict]:
    """Каналы с опубликованным постом объявления — чтобы обновить пост после правки."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT channel_id, message_id
            FROM listing_channels
            WHERE listing_id = %s AND status = 'active' AND message_id IS NOT NULL
            """,
            (listing_id,),
        )
        return cur.fetchall()


def get_seller_listings(seller_id: int) -> list[dict]:
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM listings WHERE seller_id = %s AND status != 'deleted' ORDER BY created_at DESC",
            (seller_id,),
        )
        return cur.fetchall()


def get_listings_for_moderation(channel_id: int, limit: int = 1) -> list[dict]:
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT l.*, lc.channel_id, lc.message_id
            FROM listings l
            JOIN listing_channels lc ON lc.listing_id = l.listing_id
            WHERE lc.channel_id = %s AND lc.status = 'pending'
            ORDER BY l.created_at ASC
            LIMIT %s
            """,
            (channel_id, limit),
        )
        return cur.fetchall()


def get_pending_listings_count(channel_id: int) -> int:
    with db_cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS c FROM listing_channels WHERE channel_id = %s AND status = 'pending'",
            (channel_id,),
        )
        return cur.fetchone()["c"]


def search_listings_in_channel(
    channel_id: int,
    category_id: Optional[int] = None,
    search_words: Optional[list[str]] = None,
    exclude_words: Optional[list[str]] = None,
    limit: int = 50,
    offset: int = 0,
    category_ids: Optional[list[int]] = None,
) -> list[dict]:
    """
    Поиск активных объявлений в канале с поддержкой include/exclude слов.
    Все параметры параметризованы.

    `category_ids` — раздел целиком: объявления самого узла и всех вложенных
    (для кнопки «всё в разделе»). Если не задан, фильтр идёт по одному `category_id`.
    """
    # DISTINCT не нужен: в listing_channels первичный ключ (listing_id, channel_id),
    # а фильтр идёт по одному каналу — дублей строк не будет. С DISTINCT PostgreSQL
    # отвергал сортировку по l.created_at, которого нет в списке выборки (42P10).
    query = """
        SELECT l.listing_id, l.title, l.price, l.description, l.contact_info, l.is_promoted
        FROM listings l
        JOIN listing_channels lc ON lc.listing_id = l.listing_id
        WHERE lc.channel_id = %s AND lc.status = 'active'
    """
    params: list = [channel_id]

    if category_ids:
        query += " AND l.category_id = ANY(%s)"
        params.append(list(category_ids))
    elif category_id is not None:
        query += " AND l.category_id = %s"
        params.append(category_id)

    if search_words:
        for word in search_words:
            query += (
                " AND (l.search_text LIKE %s OR (l.search_text IS NULL AND "
                "(l.title ILIKE %s OR l.description ILIKE %s)))"
            )
            pattern = _search_like(word)
            params.extend([pattern, pattern, pattern])

    if exclude_words:
        for word in exclude_words:
            query += " AND (l.search_text IS NULL OR l.search_text NOT LIKE %s)"
            params.append(_search_like(word))

    query += (
        " ORDER BY l.is_promoted DESC, l.promoted_at ASC NULLS LAST,"
        " l.created_at DESC LIMIT %s OFFSET %s"
    )
    params.extend([limit, offset])

    with db_cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def search_listings_across_channels(
    category_id: Optional[int] = None,
    search_words: Optional[list[str]] = None,
    exclude_words: Optional[list[str]] = None,
    limit: int = 10,
    offset: int = 0,
    category_ids: Optional[list[int]] = None,
) -> list[dict]:
    """Поиск по всем активным городам — когда покупатель ещё не выбрал город.

    Иначе поиск по несуществующему каналу (city_channel_id = NULL) всегда даёт
    «ничего не найдено», что и случилось при первом тесте.

    Пауза канала останавливает только приём новых объявлений: уже опубликованное
    продолжает находиться, поэтому `is_paused` здесь не фильтруется.
    """
    query = """
        SELECT l.listing_id, l.title, l.price, l.description, l.contact_info, l.is_promoted
        FROM listings l
        WHERE l.listing_id IN (
            SELECT lc.listing_id
            FROM listing_channels lc
            JOIN channels c ON c.channel_id = lc.channel_id
            WHERE lc.status = 'active' AND c.is_active
        )
    """
    params: list = []
    if category_ids:
        query += " AND l.category_id = ANY(%s)"
        params.append(list(category_ids))
    elif category_id is not None:
        query += " AND l.category_id = %s"
        params.append(category_id)
    for word in search_words or []:
        query += (
            " AND (l.search_text LIKE %s OR (l.search_text IS NULL AND "
            "(l.title ILIKE %s OR l.description ILIKE %s)))"
        )
        pattern = _search_like(word)
        params.extend([pattern, pattern, pattern])
    for word in exclude_words or []:
        query += " AND (l.search_text IS NULL OR l.search_text NOT LIKE %s)"
        params.append(_search_like(word))
    query += (
        " ORDER BY l.is_promoted DESC, l.promoted_at ASC NULLS LAST,"
        " l.created_at DESC LIMIT %s OFFSET %s"
    )
    params.extend([limit, offset])
    with db_cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def count_listings_across_channels(
    category_id: Optional[int] = None,
    search_words: Optional[list[str]] = None,
    exclude_words: Optional[list[str]] = None,
    category_ids: Optional[list[int]] = None,
) -> int:
    """Число объявлений по всем активным городам (для пагинации такого поиска)."""
    query = """
        SELECT COUNT(*) AS c
        FROM listings l
        WHERE l.listing_id IN (
            SELECT lc.listing_id
            FROM listing_channels lc
            JOIN channels c ON c.channel_id = lc.channel_id
            WHERE lc.status = 'active' AND c.is_active
        )
    """
    params: list = []
    if category_ids:
        query += " AND l.category_id = ANY(%s)"
        params.append(list(category_ids))
    elif category_id is not None:
        query += " AND l.category_id = %s"
        params.append(category_id)
    for word in search_words or []:
        query += (
            " AND (l.search_text LIKE %s OR (l.search_text IS NULL AND "
            "(l.title ILIKE %s OR l.description ILIKE %s)))"
        )
        pattern = _search_like(word)
        params.extend([pattern, pattern, pattern])
    for word in exclude_words or []:
        query += " AND (l.search_text IS NULL OR l.search_text NOT LIKE %s)"
        params.append(_search_like(word))
    with db_cursor() as cur:
        cur.execute(query, params)
        return cur.fetchone()["c"]


_TRIGRAMS: Optional[bool] = None


def trigrams_available() -> bool:
    """Есть ли в базе pg_trgm (проверяется один раз за процесс)."""
    global _TRIGRAMS
    if _TRIGRAMS is None:
        try:
            with db_cursor() as cur:
                cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
                _TRIGRAMS = cur.fetchone() is not None
        except Exception:
            _TRIGRAMS = False
    return bool(_TRIGRAMS)


def search_listings_fuzzy(
    channel_id: Optional[int],
    search_words: list[str],
    exclude_words: Optional[list[str]] = None,
    limit: int = 10,
    offset: int = 0,
    threshold: float = 0.2,
    category_ids: Optional[list[int]] = None,
    category_id: Optional[int] = None,
) -> list[dict]:
    """Поиск с опечатками: similarity() из pg_trgm вместо точного вхождения.

    Используется как запасной вариант, когда обычный поиск ничего не нашёл:
    «амнизия» найдёт «Амнезия».
    """
    if not search_words:
        return []
    query = """
        SELECT l.listing_id, l.title, l.price, l.description, l.contact_info, l.is_promoted
        FROM listings l
        JOIN listing_channels lc ON lc.listing_id = l.listing_id
        WHERE lc.status = 'active'
    """
    params: list = []
    if channel_id:
        query += " AND lc.channel_id = %s"
        params.append(channel_id)
    if category_ids:
        query += " AND l.category_id = ANY(%s)"
        params.append(list(category_ids))
    elif category_id is not None:
        query += " AND l.category_id = %s"
        params.append(category_id)
    for word in search_words:
        query += " AND similarity(l.search_text, %s) > %s"
        params.extend([word.lower(), threshold])
    for word in exclude_words or []:
        query += " AND (l.search_text IS NULL OR l.search_text NOT LIKE %s)"
        params.append(_search_like(word))
    query += (
        " ORDER BY l.is_promoted DESC, l.promoted_at ASC NULLS LAST,"
        " l.created_at DESC LIMIT %s OFFSET %s"
    )
    params.extend([limit, offset])
    with db_cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def search_blob(title: Optional[str], description: Optional[str]) -> str:
    """Нормализованный текст для поиска: нижний регистр считается в Python.

    Postgres-овый `ILIKE` зависит от коллации и для кириллицы не всегда складывает
    регистр, а клавиатура Android пишет первое слово с большой буквы — поэтому
    сравниваем заранее приведённые к нижнему регистру строки.
    """
    return f"{title or ''} {description or ''}".strip().lower()


def _search_like(word: str) -> str:
    """Образец для поиска по search_text: «Роза» находит «Розы» и «розы».

    Морфологии в Postgres нет (без расширений), поэтому для слов от 4 символов
    отбрасываем последнюю букву — этого хватает для падежных окончаний.

    Метки LIKE экранируются (`utils.validation.likeword`): иначе запрос «%» находил
    бы все объявления, а «_» — любое слово из одного символа.
    """
    w = (word or "").strip().lower()
    if len(w) >= 4:
        w = w[:-1]
    return likeword(w)


def count_search_listings(
    channel_id: int,
    category_id: Optional[int] = None,
    search_words: Optional[list[str]] = None,
    exclude_words: Optional[list[str]] = None,
    category_ids: Optional[list[int]] = None,
) -> int:
    query = """
        SELECT COUNT(DISTINCT l.listing_id) AS c
        FROM listings l
        JOIN listing_channels lc ON lc.listing_id = l.listing_id
        WHERE lc.channel_id = %s AND lc.status = 'active'
    """
    params: list = [channel_id]
    if category_ids:
        query += " AND l.category_id = ANY(%s)"
        params.append(list(category_ids))
    elif category_id is not None:
        query += " AND l.category_id = %s"
        params.append(category_id)
    if search_words:
        for word in search_words:
            query += (
                " AND (l.search_text LIKE %s OR (l.search_text IS NULL AND "
                "(l.title ILIKE %s OR l.description ILIKE %s)))"
            )
            pattern = _search_like(word)
            params.extend([pattern, pattern, pattern])
    if exclude_words:
        for word in exclude_words:
            query += " AND (l.search_text IS NULL OR l.search_text NOT LIKE %s)"
            params.append(_search_like(word))

    with db_cursor() as cur:
        cur.execute(query, params)
        return cur.fetchone()["c"]


def get_listings_expiring_soon(days: int) -> list[dict]:
    """Объявления, которым осталось меньше `days` дней до автоудаления.

    Возвращаются только те, о которых продавца ещё не предупреждали.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT listing_id, seller_id, title,
                   ((created_at + make_interval(days => %s::int))::date - CURRENT_DATE) AS days_left
            FROM listings
            WHERE status IN ('active', 'pending')
              AND expiry_warned_at IS NULL
              AND created_at + make_interval(days => %s::int)
                  BETWEEN NOW() AND NOW() + make_interval(days => %s::int)
            ORDER BY created_at
            """,
            (LISTING_AUTODELETE_DAYS, LISTING_AUTODELETE_DAYS, days),
        )
        return cur.fetchall()


def mark_expiry_warned(listing_id: int) -> None:
    """Отмечает, что продавец предупреждён — повторно не пишем."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE listings SET expiry_warned_at = NOW() WHERE listing_id = %s",
            (listing_id,),
        )


def autodelete_old_listings() -> int:
    """Удаляет (помечает deleted) объявления старше LISTING_AUTODELETE_DAYS дней."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listings SET status = 'deleted', deleted_at = NOW()
            WHERE status IN ('active', 'sold')
              AND created_at < NOW() - make_interval(days => %s)
            RETURNING listing_id
            """,
            (LISTING_AUTODELETE_DAYS,),
        )
        deleted = cur.fetchall()
        if deleted:
            cur.execute(
                "UPDATE listing_channels SET status = 'deleted' WHERE listing_id = ANY(%s)",
                ([r["listing_id"] for r in deleted],),
            )
        return len(deleted)


def purge_deleted_listings(retention_days: int) -> dict:
    """Удаляет содержание снятых объявлений по истечении срока хранения.

    Политика (п. 6.5) обещает: после снятия объявления данные хранятся не более
    30 дней. До этой функции в базе оставалось всё навсегда — soft-delete есть,
    а удаления не было.

    Платёжные записи по налоговому законодательству удалять нельзя, поэтому
    объявления, у которых есть платежи, не удаляются, а **обезличиваются**: цена
    и номер платежа остаются для учёта, текста, контакта и фото больше нет.

    Возвращает счётчики: сколько удалено и сколько обезличено.
    """
    with db_cursor() as cur:
        # 1) Обезличить снятые объявления с платежами (их строку удалять нельзя)
        cur.execute(
            """
            UPDATE listings AS l
            SET title = '[удалено]', description = NULL, contact_info = '',
                search_text = NULL, is_promoted = FALSE, promoted_until = NULL
            WHERE l.status = 'deleted'
              AND COALESCE(l.deleted_at, l.created_at) < NOW() - make_interval(days => %s)
              AND EXISTS (SELECT 1 FROM payments p WHERE p.listing_id = l.listing_id)
              AND (l.title <> '[удалено]' OR l.contact_info <> ''
                   OR l.description IS NOT NULL OR l.search_text IS NOT NULL)
            RETURNING l.listing_id
            """,
            (retention_days,),
        )
        anonymized = [row["listing_id"] for row in cur.fetchall() or []]
        if anonymized:
            cur.execute(
                "DELETE FROM listing_photos WHERE listing_id = ANY(%s)", (anonymized,)
            )

        # 2) Удалить остальные: фото, публикации и жалобы уходят каскадом
        cur.execute(
            """
            DELETE FROM listings AS l
            WHERE l.status = 'deleted'
              AND COALESCE(l.deleted_at, l.created_at) < NOW() - make_interval(days => %s)
              AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.listing_id = l.listing_id)
            RETURNING l.listing_id
            """,
            (retention_days,),
        )
        deleted = [row["listing_id"] for row in cur.fetchall() or []]

    logger.info(
        "Хранение: удалено снятых объявлений %s, обезличено (есть платежи) %s",
        len(deleted), len(anonymized),
    )
    return {"deleted": len(deleted), "anonymized": len(anonymized)}


def purge_old_payments(retention_days: int) -> int:
    """Удаляет платёжные записи старше срока хранения.

    Налог считается по месяцу в ЮKassa и «Мой налог», поэтому держать суммы в базе
    бота дольше нужно только для разбора спорных случаев — по умолчанию 60 дней.

    Удаляются только **завершённые** платежи (`succeeded`/`cancelled`/`failed`):
    ожидающие оплаты остаются, даже если созданы давно, иначе человек оплатит
    заявку, которой уже нет. `payment_channels` уходит каскадом (FK ON DELETE CASCADE).
    """
    with db_cursor() as cur:
        cur.execute(
            """
            DELETE FROM payments
            WHERE status IN ('succeeded', 'cancelled', 'failed', 'canceled')
              AND COALESCE(paid_at, created_at) < NOW() - make_interval(days => %s)
            RETURNING payment_id
            """,
            (retention_days,),
        )
        removed = len(cur.fetchall() or [])
    if removed:
        logger.info(
            "Хранение: удалено платёжных записей %s (старше %s дней)",
            removed, retention_days,
        )
    return removed


# ==================== Модерация (доп.) ====================

def get_any_pending_listing() -> Optional[dict]:
    """Возвращает любое pending-объявление (для админа)."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT l.*, lc.channel_id, lc.message_id
            FROM listings l
            JOIN listing_channels lc ON lc.listing_id = l.listing_id
            WHERE lc.status = 'pending'
            ORDER BY l.created_at ASC
            LIMIT 1
            """
        )
        return cur.fetchone()


def get_pending_count_all() -> int:
    with db_cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM listing_channels WHERE status = 'pending'")
        return cur.fetchone()["c"]


def get_moderator_channels(user_id: int) -> list[dict]:
    """Каналы, за которые отвечает пользователь: свои (как владелец) и выданные ему."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT c.* FROM channels c
            WHERE c.is_active = TRUE
              AND (
                    c.owner_user_id = %s
                 OR EXISTS (
                        SELECT 1 FROM moderators m
                        WHERE m.channel_id = c.channel_id AND m.user_id = %s
                    )
              )
            ORDER BY c.city
            """,
            (user_id, user_id),
        )
        return cur.fetchall()


def get_stats_for_channel(channel_id: int) -> dict:
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE lc.status = 'pending') AS pending,
                COUNT(*) FILTER (WHERE lc.status = 'active')  AS active,
                COUNT(*) FILTER (WHERE lc.status = 'sold')    AS sold,
                COUNT(*) FILTER (WHERE lc.status = 'rejected') AS rejected
            FROM listing_channels lc
            WHERE lc.channel_id = %s
            """,
            (channel_id,),
        )
        return dict(cur.fetchone())


def get_stats_global() -> dict:
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'pending')  AS pending,
                COUNT(*) FILTER (WHERE status = 'active')   AS active,
                COUNT(*) FILTER (WHERE status = 'sold')     AS sold,
                COUNT(*) FILTER (WHERE status = 'rejected') AS rejected,
                COUNT(*) FILTER (WHERE status = 'deleted')  AS deleted
            FROM listings
            """
        )
        row = dict(cur.fetchone())
        cur.execute("SELECT COUNT(*) AS c FROM channels WHERE is_active = TRUE")
        row["channels"] = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM users")
        row["users"] = cur.fetchone()["c"]
        return row


def get_all_channels_for_admin() -> list[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM channels ORDER BY city")
        return cur.fetchall()


def update_channel_title(channel_id: int, new_title: str) -> None:
    """Настоящее название канала в MAX — только для админки.

    В MAX канал может называться как угодно («Объявления Москвы», «Отдам даром
    Москва»), а в нашей системе у него одно стандартное имя — `city` («Москва»).
    Поэтому это поле не показывается продавцу и покупателю: его правит MAX, когда
    канал переименовывают в мессенджере, и по нему админ узнаёт канал в списке.
    """
    with db_cursor() as cur:
        cur.execute("UPDATE channels SET title = %s WHERE channel_id = %s", (new_title, channel_id))


def rename_channel_city(channel_id: int, new_city: str) -> None:
    """Системное название («Москва») — то, что видят продавцы и покупатели везде.

    Отдельная сущность от `title`: в MAX канал называется «Объявления Москвы», а в
    каталоге, постах, у продавца и покупателя — «Москва». Меняется в админке
    («Переименовать»), в MAX на это не влияет.
    """
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET city = %s WHERE channel_id = %s",
            (new_city[:100], channel_id),
        )


def channel_header_text(channel: Optional[dict]) -> str:
    """Текст шапки канала: свой, если админ его задал, иначе стандартный из кода."""
    text = (channel or {}).get("header_text")
    if text and str(text).strip():
        return str(text)
    # Импорт внутри функции: max_api тянет config, а models импортируется раньше
    from max_api import MaxAPI

    return MaxAPI.CHANNEL_HEADER_TEXT


def set_channel_header_text(channel_id: int, text: Optional[str]) -> None:
    """Задаёт свой текст шапки канала. Пустая строка — вернуть стандартный."""
    value = (text or "").strip() or None
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET header_text = %s WHERE channel_id = %s",
            (value, channel_id),
        )


def set_channel_header_mid(channel_id: int, header_mid: Optional[str]) -> None:
    """Запоминает mid опубликованной шапки: по нему её обновляем и возвращаем."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET header_mid = %s WHERE channel_id = %s",
            (header_mid or None, channel_id),
        )


def deactivate_channel(channel_id: int) -> None:
    with db_cursor() as cur:
        cur.execute("UPDATE channels SET is_active = FALSE WHERE channel_id = %s", (channel_id,))


def mark_channel_messages_deleted(channel_id: int) -> None:
    """Помечает все объявления канала как deleted (при отказе от сотрудничества)."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE listing_channels SET status = 'deleted' WHERE channel_id = %s",
            (channel_id,),
        )
        cur.execute(
            """
            UPDATE listings SET status = 'deleted', deleted_at = NOW()
            WHERE listing_id IN (
                SELECT listing_id FROM listing_channels WHERE channel_id = %s
            ) AND status NOT IN ('deleted', 'sold')
            """,
            (channel_id,),
        )


def find_channel_by_city(city: str) -> Optional[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM channels WHERE LOWER(city) = LOWER(%s) LIMIT 1", (city.strip(),))
        return cur.fetchone()

def user_is_moderator(user_id: int) -> bool:
    """Есть ли у пользователя хоть один канал — назначенный или свой.

    Владелец канала не попадает в таблицу `moderators` (он хранится в
    `channels.owner_user_id`), поэтому проверяем оба места: иначе после возврата
    в главное меню у владельца пропадала кнопка панели.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM moderators WHERE user_id = %s
            UNION ALL
            SELECT 1 FROM channels
            WHERE owner_user_id = %s AND is_active = TRUE
            LIMIT 1
            """,
            (user_id, user_id),
        )
        return cur.fetchone() is not None


def user_is_channel_owner(user_id: int) -> bool:
    """Владеет ли пользователь хотя бы одним активным каналом (для названия панели)."""
    with db_cursor() as cur:
        cur.execute(
            "SELECT 1 FROM channels WHERE owner_user_id = %s AND is_active = TRUE LIMIT 1",
            (user_id,),
        )
        return cur.fetchone() is not None


# ==================== Журнал действий ====================

def log_action(
    actor_id: Optional[int],
    action: str,
    entity: Optional[str] = None,
    entity_id=None,
    channel_id: Optional[int] = None,
    details: Optional[str] = None,
) -> None:
    """Пишет действие в журнал аудита.

    Сбой журнала не должен ломать основной сценарий (одобрение объявления и т. п.),
    поэтому ошибка только логируется.
    """
    try:
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO audit_log (actor_id, action, entity, entity_id, channel_id, details)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    actor_id,
                    action,
                    entity,
                    None if entity_id is None else str(entity_id),
                    channel_id,
                    details,
                ),
            )
    except Exception:
        logger.exception("Не удалось записать действие %s в журнал аудита", action)


def get_audit_log(limit: int = 15) -> list[dict]:
    """Последние действия по всей системе (для админа)."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT a.*, u.username
            FROM audit_log a
            LEFT JOIN users u ON u.user_id = a.actor_id
            ORDER BY a.created_at DESC, a.log_id DESC
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def get_channel_audit(channel_id: int, limit: int = 10) -> list[dict]:
    """Последние действия по конкретному каналу (для владельца канала)."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT a.*, u.username
            FROM audit_log a
            LEFT JOIN users u ON u.user_id = a.actor_id
            WHERE a.channel_id = %s
            ORDER BY a.created_at DESC, a.log_id DESC
            LIMIT %s
            """,
            (channel_id, limit),
        )
        return cur.fetchall()


# ==================== Тихий режим уведомлений ====================
# channel_id = 0 — «все каналы»: так админ выключает уведомления только себе,
# никого об этом не уведомляя.

def set_mute(user_id: int, channel_id: Optional[int], hours: int) -> None:
    """Включает тихий режим на указанное число часов."""
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO moderation_mutes (user_id, channel_id, until)
            VALUES (%s, %s, NOW() + make_interval(hours => %s))
            ON CONFLICT (user_id, channel_id)
                DO UPDATE SET until = EXCLUDED.until
            """,
            (user_id, channel_id or 0, hours),
        )


def clear_mute(user_id: int, channel_id: Optional[int]) -> None:
    """Выключает тихий режим и для канала, и для «всех каналов»."""
    with db_cursor() as cur:
        cur.execute(
            "DELETE FROM moderation_mutes WHERE user_id = %s AND channel_id IN (%s, 0)",
            (user_id, channel_id or 0),
        )


def get_mute_until(user_id: int, channel_id: Optional[int] = None):
    """До какого времени включён тихий режим (None — уведомления приходят)."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT MAX(until) AS until FROM moderation_mutes
            WHERE user_id = %s AND channel_id IN (%s, 0) AND until > NOW()
            """,
            (user_id, channel_id or 0),
        )
        row = cur.fetchone()
        return row["until"] if row else None


def is_muted(user_id: int, channel_id: Optional[int] = None) -> bool:
    return get_mute_until(user_id, channel_id) is not None


def get_channel_staff(channel_id: int) -> list[dict]:
    """Владелец и назначенные модераторы канала — те, кого нужно уведомлять."""
    with db_cursor() as cur:
        cur.execute("SELECT owner_user_id FROM channels WHERE channel_id = %s", (channel_id,))
        row = cur.fetchone()
        owner_id = row["owner_user_id"] if row else None
        cur.execute("SELECT user_id FROM moderators WHERE channel_id = %s", (channel_id,))
        moderator_ids = [r["user_id"] for r in cur.fetchall()]

    staff: list[dict] = []
    if owner_id:
        staff.append({"user_id": owner_id, "is_owner": True})
    for uid in moderator_ids:
        if uid != owner_id:
            staff.append({"user_id": uid, "is_owner": False})
    return staff


# ==================== Жалобы и блокировки ====================

REPORT_REASONS = {
    "fraud": "Мошенничество или обман",
    "spam": "Спам или реклама",
    "forbidden": "Запрещённый товар",
    "other": "Другое",
}


def create_report(
    listing_id: int,
    reporter_id: int,
    reason: str,
    channel_id: Optional[int] = None,
    comment: Optional[str] = None,
) -> bool:
    """Регистрирует жалобу. False — если этот пользователь уже жаловался на объявление."""
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO reports (listing_id, channel_id, reporter_id, reason, comment)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (listing_id, reporter_id) DO NOTHING
            RETURNING report_id
            """,
            (listing_id, channel_id, reporter_id, reason, comment),
        )
        return cur.fetchone() is not None


def count_new_reports(listing_id: int) -> int:
    """Сколько жалоб по объявлению ещё не рассмотрено."""
    with db_cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS c FROM reports WHERE listing_id = %s AND status = 'new'",
            (listing_id,),
        )
        return cur.fetchone()["c"]


def count_unreviewed_reports() -> int:
    """Сколько жалоб не рассмотрено всего (для сводки администратору)."""
    with db_cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM reports WHERE status = 'new'")
        return cur.fetchone()["c"]


def get_new_reports(limit: int = 10) -> list[dict]:
    """Нерассмотренные жалобы для админ-панели."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT r.*, l.title AS listing_title, l.seller_id, l.status AS listing_status,
                   u.username AS reporter_username
            FROM reports r
            LEFT JOIN listings l ON l.listing_id = r.listing_id
            LEFT JOIN users u ON u.user_id = r.reporter_id
            WHERE r.status = 'new'
            ORDER BY r.created_at ASC
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def get_report(report_id: int) -> Optional[dict]:
    """Одна жалоба со сведениями об объявлении и заявителе."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT r.*, l.title AS listing_title, l.seller_id, l.status AS listing_status,
                   u.username AS reporter_username
            FROM reports r
            LEFT JOIN listings l ON l.listing_id = r.listing_id
            LEFT JOIN users u ON u.user_id = r.reporter_id
            WHERE r.report_id = %s
            """,
            (report_id,),
        )
        return cur.fetchone()


def mark_listing_reports_reviewed(listing_id: int, reviewer_id: int) -> int:
    """Закрывает все открытые жалобы по объявлению. Возвращает их число."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE reports SET status = 'reviewed', reviewed_at = NOW(), reviewed_by = %s
            WHERE listing_id = %s AND status = 'new'
            """,
            (reviewer_id, listing_id),
        )
        return cur.rowcount


def replace_listing_photos(listing_id: int, payloads: list) -> None:
    """Заменяет все фото объявления присланным набором (правка из мини-приложения).

    Порядок сохраняется: первый элемент — обложка.
    """
    with db_cursor() as cur:
        cur.execute("DELETE FROM listing_photos WHERE listing_id = %s", (listing_id,))
        for index, payload in enumerate(payloads or []):
            value = (
                json.dumps(payload, ensure_ascii=False)
                if isinstance(payload, dict) else str(payload)
            )
            cur.execute(
                "INSERT INTO listing_photos (listing_id, file_id, sort_order) "
                "VALUES (%s, %s, %s)",
                (listing_id, value, index),
            )


# ==================== Ключи попыток мини-приложения ====================
#
# Когда Redis недоступен (а на Amvera он чаще всего недоступен), идемпотентность
# отправки живёт в базе: переживает перезапуск контейнера, в отличие от словаря в
# памяти процесса. Просроченная запись считается свободной.

def claim_attempt_key(key: str, ttl_seconds: int = 600) -> tuple[bool, Optional[int]]:
    """Занимает ключ попытки: `(новая ли, id уже созданного объявления)`."""
    with db_cursor() as cur:
        cur.execute(
            "DELETE FROM miniapp_attempts WHERE attempt_key = %s AND expires_at < NOW()",
            (key,),
        )
        # ON CONFLICT DO NOTHING — атомарная проверка: из двух одновременных
        # запросов строку вставит ровно один.
        cur.execute(
            """
            INSERT INTO miniapp_attempts (attempt_key, listing_id, expires_at)
            VALUES (%s, NULL, NOW() + make_interval(secs => %s))
            ON CONFLICT (attempt_key) DO NOTHING
            RETURNING attempt_key
            """,
            (key, int(ttl_seconds)),
        )
        if cur.fetchone():
            return True, None
        cur.execute(
            "SELECT listing_id FROM miniapp_attempts WHERE attempt_key = %s", (key,)
        )
        row = cur.fetchone()
    return False, (row["listing_id"] if row else None)


def remember_attempt_key(key: str, listing_id: int, ttl_seconds: int = 600) -> None:
    """Запоминает, какое объявление создано этой попыткой."""
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO miniapp_attempts (attempt_key, listing_id, expires_at)
            VALUES (%s, %s, NOW() + make_interval(secs => %s))
            ON CONFLICT (attempt_key) DO UPDATE
               SET listing_id = EXCLUDED.listing_id,
                   expires_at = EXCLUDED.expires_at
            """,
            (key, int(listing_id), int(ttl_seconds)),
        )


def release_attempt_key(key: str) -> None:
    """Снимает метку: создание не удалось, повтор должен пройти."""
    with db_cursor() as cur:
        cur.execute("DELETE FROM miniapp_attempts WHERE attempt_key = %s", (key,))


def purge_expired_attempts() -> int:
    """Убирает истёкшие ключи: иначе таблица растёт с каждой отправкой."""
    with db_cursor() as cur:
        cur.execute("DELETE FROM miniapp_attempts WHERE expires_at < NOW()")
        return cur.rowcount


def get_listing_channels(listing_ids: list[int]) -> dict[int, list[dict]]:
    """Опубликованные каналы объявлений: {listing_id: [{"id", "city"}]}.

    Нужно «Моим объявлениям»: закрепить объявление можно в конкретном канале
    города, и приложение должно знать, какие города у него есть. В `city` —
    системное название («Москва»), как в каталоге.
    """
    if not listing_ids:
        return {}
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT lc.listing_id, c.channel_id,
                   COALESCE(NULLIF(c.city, ''), c.title) AS city
            FROM listing_channels lc
            JOIN channels c ON c.channel_id = lc.channel_id
            WHERE lc.listing_id = ANY(%s) AND lc.status = 'active'
            ORDER BY COALESCE(NULLIF(c.city, ''), c.title)
            """,
            (list(listing_ids),),
        )
        rows = cur.fetchall()
    result: dict[int, list[dict]] = {}
    for row in rows:
        result.setdefault(row["listing_id"], []).append(
            {"id": row["channel_id"], "city": row["city"]}
        )
    return result


def get_listing_cities(listing_ids: list[int]) -> dict[int, list[str]]:
    """Системное название канала объявления («Москва») — то, что видит человек.

    Именно `city`, а не `title`: в MAX канал называется «Объявления Москвы», и это
    не должно попадать в каталог. `title` — запасной вариант для строк, где
    системное имя пустое.
    """
    if not listing_ids:
        return {}
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT lc.listing_id, COALESCE(NULLIF(c.city, ''), c.title) AS city
            FROM listing_channels lc
            JOIN channels c ON c.channel_id = lc.channel_id
            WHERE lc.listing_id = ANY(%s)
              AND lc.status IN ('active', 'pending', 'publishing')
            ORDER BY COALESCE(NULLIF(c.city, ''), c.title)
            """,
            (list(listing_ids),),
        )
        rows = cur.fetchall()
    result: dict[int, list[str]] = {}
    for row in rows:
        result.setdefault(row["listing_id"], []).append(row["city"])
    return result


def add_listing_channel(listing_id: int, channel_id: int) -> None:
    """Добавляет объявлению ещё один канал: там оно ждёт модерации.

    Правка может расширить географию — новый город проходит проверку так же, как
    при первой подаче, поэтому статус `pending`, а не `active`.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO listing_channels (listing_id, channel_id, status, message_id)
            VALUES (%s, %s, 'pending', NULL)
            ON CONFLICT (listing_id, channel_id) DO UPDATE
                SET status = 'pending', message_id = NULL
            """,
            (listing_id, channel_id),
        )


def remove_listing_channel(listing_id: int, channel_id: int) -> None:
    """Убирает канал из объявления (строка остаётся как история, статус `deleted`)."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels SET status = 'deleted', message_id = NULL
            WHERE listing_id = %s AND channel_id = %s
            """,
            (listing_id, channel_id),
        )


def get_listing_channel_ids(listing_id: int) -> list[int]:
    """Каналы, в которых объявление было опубликовано или ждёт модерации."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT channel_id FROM listing_channels
            WHERE listing_id = %s AND status IN ('active', 'pending', 'publishing')
            """,
            (listing_id,),
        )
        return [r["channel_id"] for r in cur.fetchall()]


def get_published_channel_ids(listing_id: int) -> list[int]:
    """Каналы, где объявление реально опубликовано (active) — для разнесения платежей."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT channel_id FROM listing_channels
            WHERE listing_id = %s AND status = 'active'
            ORDER BY channel_id
            """,
            (listing_id,),
        )
        return [r["channel_id"] for r in cur.fetchall()]


def pause_listing(listing_id: int, reason: Optional[str] = None) -> int:
    """Скрывает объявление из каталога: активные каналы переходят в статус paused.

    Посты в каналах не удаляем — решение остаётся за админом, поэтому действие
    обратимо (см. restore_listing).
    """
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels
            SET status = 'paused', rejection_reason = COALESCE(%s, rejection_reason)
            WHERE listing_id = %s AND status IN ('active', 'publishing')
            """,
            (reason, listing_id),
        )
        changed = cur.rowcount
        _recompute_listing_status(cur, listing_id)
        return changed


def pause_seller_listings(seller_id: int, reason: Optional[str] = None) -> int:
    """Скрывает все активные объявления продавца (при блокировке)."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels lc SET status = 'paused',
                   rejection_reason = COALESCE(%s, rejection_reason)
            FROM listings l
            WHERE lc.listing_id = l.listing_id
              AND l.seller_id = %s
              AND lc.status IN ('active', 'publishing')
            """,
            (reason, seller_id),
        )
        changed = cur.rowcount
        cur.execute("SELECT DISTINCT listing_id FROM listings WHERE seller_id = %s", (seller_id,))
        for row in cur.fetchall():
            _recompute_listing_status(cur, row["listing_id"])
        return changed


def restore_listing(listing_id: int) -> int:
    """Возвращает скрытое объявление: в канал — active, в очередь — pending."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels
            SET status = CASE WHEN message_id IS NOT NULL THEN 'active' ELSE 'pending' END
            WHERE listing_id = %s AND status = 'paused'
            """,
            (listing_id,),
        )
        changed = cur.rowcount
        _recompute_listing_status(cur, listing_id)
        return changed


def is_user_blocked(user_id: int) -> bool:
    with db_cursor() as cur:
        cur.execute("SELECT is_blocked FROM users WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        return bool(row and row["is_blocked"])


def set_user_blocked(user_id: int, blocked: bool) -> None:
    with db_cursor() as cur:
        cur.execute("UPDATE users SET is_blocked = %s WHERE user_id = %s", (blocked, user_id))


# ==================== Продвижение и платежи ====================

def activate_promotion(listing_id: int, days: int) -> None:
    """Включает продвижение объявления на N дней (продлевает, если уже активно).

    `promoted_at` запоминаем при первом включении: в каталоге выделенные стоят
    в порядке очереди покупки, и продление не должно переносить объявление в конец.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listings
            SET is_promoted = TRUE,
                promoted_at = COALESCE(promoted_at, NOW()),
                promoted_until = GREATEST(COALESCE(promoted_until, NOW()), NOW())
                                 + make_interval(days => %s::int)
            WHERE listing_id = %s
            """,
            (days, listing_id),
        )


def get_promoted_listing_ids() -> list[int]:
    """Id активных объявлений с продвижением — для перерисовки их постов при старте.

    Оформление платного поста живёт только в канале, и без перерисовки уже
    опубликованные посты остаются со старым видом: в канале их некому обновить.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT listing_id FROM listings
            WHERE is_promoted = TRUE AND status = 'active'
            ORDER BY listing_id
            """
        )
        return [row["listing_id"] for row in cur.fetchall()]


def expire_promotions() -> list[int]:
    """Снимает продвижение с истёкших объявлений. Возвращает их id (для правки постов)."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listings SET is_promoted = FALSE, promoted_until = NULL,
                                promoted_at = NULL
            WHERE is_promoted = TRUE AND promoted_until IS NOT NULL AND promoted_until < NOW()
            RETURNING listing_id
            """
        )
        return [row["listing_id"] for row in cur.fetchall()]


# ==================== Закреп объявления в канале ====================

def get_channel_pin(channel_id: int) -> Optional[dict]:
    """Действующий закреп канала (None — места нет или срок истёк)."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT *, pinned_until AS until FROM channel_pins
            WHERE channel_id = %s AND pinned_until > NOW()
            """,
            (channel_id,),
        )
        return cur.fetchone()


def take_channel_pin(
    channel_id: int, listing_id: int, message_id: str, header_mid: str, days: int
) -> bool:
    """Занимает место закрепа на N дней. False — место уже занято.

    Просроченную строку удаляем перед вставкой: она больше не держит место.
    `header_mid` — наша шапка, которую вернём после окончания срока.
    """
    with db_cursor() as cur:
        cur.execute(
            "DELETE FROM channel_pins WHERE channel_id = %s AND pinned_until <= NOW()",
            (channel_id,),
        )
        cur.execute(
            """
            INSERT INTO channel_pins (channel_id, listing_id, message_id, header_mid,
                                      pinned_until, created_at)
            VALUES (%s, %s, %s, %s, NOW() + make_interval(days => %s), NOW())
            ON CONFLICT (channel_id) DO NOTHING
            RETURNING channel_id
            """,
            (channel_id, listing_id, message_id, header_mid, int(days)),
        )
        return cur.fetchone() is not None


def get_expired_pins(limit: int = 20) -> list[dict]:
    """Закрепы, у которых истёк срок — их надо снять и вернуть шапку."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT *, pinned_until AS until FROM channel_pins
            WHERE pinned_until <= NOW() ORDER BY pinned_until LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def drop_channel_pin(channel_id: int) -> None:
    with db_cursor() as cur:
        cur.execute("DELETE FROM channel_pins WHERE channel_id = %s", (channel_id,))


def get_listing_pins(listing_id: int) -> list[dict]:
    """Все действующие закрепы объявления — по каналам.

    Нужно при удалении и снятии города: место в шапке освобождаем сразу, а не
    ждём окончания оплаченного срока.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM channel_pins
            WHERE listing_id = %s AND pinned_until > NOW()
            ORDER BY channel_id
            """,
            (listing_id,),
        )
        return cur.fetchall()


def get_pins_for_listings(listing_ids: list[int]) -> dict[int, dict]:
    """Действующие закрепы объявлений: {listing_id: строка channel_pins}."""
    if not listing_ids:
        return {}
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT listing_id, channel_id, pinned_until AS until FROM channel_pins
            WHERE listing_id = ANY(%s) AND pinned_until > NOW()
            ORDER BY pinned_until DESC
            """,
            (list(listing_ids),),
        )
        rows = cur.fetchall()
    result: dict[int, dict] = {}
    for row in rows:
        result.setdefault(row["listing_id"], row)
    return result


def get_pending_payment_for(listing_id: int, kind: str) -> Optional[dict]:
    """Незакрытая заявка этого вида для объявления — чтобы не плодить дубли."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM payments
            WHERE listing_id = %s AND kind = %s AND status = 'pending'
            ORDER BY created_at DESC LIMIT 1
            """,
            (listing_id, kind),
        )
        return cur.fetchone()


def get_pending_payments_for_user(user_id: int, limit: int = 10) -> list[dict]:
    """Незакрытые заявки продавца — их сверяем с провайдером при возврате из оплаты.

    Уведомление от банка может не дойти (кабинет не настроен, сеть, задержка), и
    тогда деньги списаны, а услуга не включена. Приложение сразу после оплаты
    спрашивает у нас «а всё пришло?» — и мы проверяем эти заявки напрямую.
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM payments
            WHERE user_id = %s AND status = 'pending'
            ORDER BY created_at DESC LIMIT %s
            """,
            (user_id, limit),
        )
        return cur.fetchall()


def create_payment(
    listing_id: int,
    user_id: int,
    amount,
    days: int,
    provider: str = "manual",
    external_id: Optional[str] = None,
    kind: str = "promotion",
    channel_id: Optional[int] = None,
    category_id: Optional[int] = None,
    approved_by: Optional[int] = None,
) -> int:
    """Заявка на оплату: продвижение (`kind='promotion'`) или размещение в канале.

    Для размещения важны `channel_id` и `category_id`: по ним считается начисление
    владельцу канала, а после подтверждения оплаты бот публикует объявление.
    """
    if external_id is None:
        external_id = f"p{uuid.uuid4().hex[:12]}"
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO payments
                (listing_id, user_id, amount, days, provider, external_id,
                 kind, channel_id, category_id, approved_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING payment_id
            """,
            (listing_id, user_id, amount, days, provider, external_id,
             kind, channel_id, category_id, approved_by),
        )
        return cur.fetchone()["payment_id"]


def get_pending_payment_for_listing(listing_id: int) -> Optional[dict]:
    """Незакрытая заявка на продвижение этого объявления (чтобы не плодить дубли)."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM payments
            WHERE listing_id = %s AND status = 'pending'
            ORDER BY created_at DESC LIMIT 1
            """,
            (listing_id,),
        )
        return cur.fetchone()


def get_payment(payment_id: int) -> Optional[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM payments WHERE payment_id = %s", (payment_id,))
        return cur.fetchone()


def get_payment_by_external_id(external_id: str) -> Optional[dict]:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM payments WHERE external_id = %s", (external_id,))
        return cur.fetchone()


def get_payments_log(limit: int = 10, offset: int = 0) -> list[dict]:
    """Оплаты для админской таблицы: свежие сверху, с суммой и почтой для чека."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT p.*, l.title AS listing_title, u.username,
                   c.title AS channel_title, c.city AS channel_city
            FROM payments p
            LEFT JOIN listings l ON l.listing_id = p.listing_id
            LEFT JOIN users u ON u.user_id = p.user_id
            LEFT JOIN channels c ON c.channel_id = p.channel_id
            ORDER BY p.payment_id DESC
            LIMIT %s OFFSET %s
            """,
            (limit, max(0, offset)),
        )
        return cur.fetchall()


def count_payments() -> int:
    """Сколько всего заявок на оплату — для постраничного списка в админке."""
    with db_cursor() as cur:
        cur.execute("SELECT COUNT(*) AS total FROM payments")
        row = cur.fetchone() or {}
    return int(row.get("total") or 0)


def set_payment_email(payment_id: int, email: str) -> bool:
    """Сохраняет почту для чека, оставленную на странице после оплаты."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE payments SET email = %s WHERE payment_id = %s",
            (email, payment_id),
        )
        return cur.rowcount > 0


def add_service_message(user_id: int, mid: str, keep: int = 20) -> None:
    """Запоминает эфемерную плашку — при следующем действии её удалят.

    Живёт в базе, а не только в Redis: Redis на Amvera часто недоступен, а при
    перезапуске контейнера память пустеет, и плашки оставались в чате навсегда.
    """
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO service_messages (user_id, mid) VALUES (%s, %s) "
            "ON CONFLICT (user_id, mid) DO NOTHING",
            (user_id, str(mid)),
        )
        # Старые плашки не копим: держим только последние
        cur.execute(
            """
            DELETE FROM service_messages
            WHERE user_id = %s AND mid NOT IN (
                SELECT mid FROM service_messages
                WHERE user_id = %s ORDER BY created_at DESC LIMIT %s
            )
            """,
            (user_id, user_id, max(1, int(keep))),
        )


def pop_service_messages(user_id: int) -> list[str]:
    """Забирает и удаляет запомненные плашки пользователя (из базы)."""
    with db_cursor() as cur:
        cur.execute(
            "DELETE FROM service_messages WHERE user_id = %s RETURNING mid",
            (user_id,),
        )
        return [str(row["mid"]) for row in cur.fetchall()]


def list_pending_payments(limit: int = 10) -> list[dict]:
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT p.*, l.title AS listing_title, u.username,
                   c.title AS channel_title, c.city AS channel_city
            FROM payments p
            LEFT JOIN listings l ON l.listing_id = p.listing_id
            LEFT JOIN users u ON u.user_id = p.user_id
            LEFT JOIN channels c ON c.channel_id = p.channel_id
            WHERE p.status = 'pending'
            ORDER BY p.created_at ASC
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def mark_payment_succeeded(payment_id: int) -> bool:
    """Идемпотентно подтверждает оплату. False — платёж уже обработан."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE payments SET status = 'succeeded', paid_at = NOW()
            WHERE payment_id = %s AND status = 'pending'
            RETURNING payment_id
            """,
            (payment_id,),
        )
        return cur.fetchone() is not None


def mark_payment_cancelled(payment_id: int) -> bool:
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE payments SET status = 'cancelled'
            WHERE payment_id = %s AND status = 'pending'
            RETURNING payment_id
            """,
            (payment_id,),
        )
        return cur.fetchone() is not None


def set_payment_external_id(payment_id: int, external_id: str) -> None:
    """Сохраняет идентификатор платежа у провайдера (id платежа ЮKassa)."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE payments SET external_id = %s WHERE payment_id = %s",
            (external_id, payment_id),
        )


# ==================== Платное размещение в разделах канала ====================

def set_placement_price(channel_id: int, category_id: int, price) -> None:
    """Владелец канала назначает цену за размещение в разделе (0 — снять плату)."""
    if float(price) <= 0:
        clear_placement_price(channel_id, category_id)
        return
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO channel_placement_prices (channel_id, category_id, price, is_active)
            VALUES (%s, %s, %s, TRUE)
            ON CONFLICT (channel_id, category_id) DO UPDATE
                SET price = EXCLUDED.price, is_active = TRUE, updated_at = NOW()
            """,
            (channel_id, category_id, price),
        )


def clear_placement_price(channel_id: int, category_id: int) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            DELETE FROM channel_placement_prices
            WHERE channel_id = %s AND category_id = %s
            """,
            (channel_id, category_id),
        )


def get_channel_placement_prices(channel_id: int) -> list[dict]:
    """Платные разделы канала: цена, название раздела и уровень вложенности."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT p.category_id, p.price, c.name, c.emoji
            FROM channel_placement_prices p
            LEFT JOIN categories c ON c.category_id = p.category_id
            WHERE p.channel_id = %s AND p.is_active = TRUE
            ORDER BY c.name
            """,
            (channel_id,),
        )
        return cur.fetchall()


def find_placement_price(channel_id: int, category_id: Optional[int]) -> Optional[Decimal]:
    """Цена размещения для раздела канала с учётом вложенности.

    Цена, заданная на узел, действует и на его подкатегории, поэтому ищем по цепочке
    вверх и берём ближайшую найденную. None — размещение в этом разделе бесплатное.
    """
    if not category_id:
        return None
    with db_cursor() as cur:
        cur.execute(
            """
            WITH RECURSIVE chain AS (
                SELECT category_id, parent_id, 1 AS depth
                FROM categories WHERE category_id = %s
                UNION ALL
                SELECT c.category_id, c.parent_id, chain.depth + 1
                FROM categories c JOIN chain ON c.category_id = chain.parent_id
            )
            SELECT p.price
            FROM chain
            JOIN channel_placement_prices p ON p.category_id = chain.category_id
            WHERE p.channel_id = %s AND p.is_active = TRUE
            ORDER BY chain.depth
            LIMIT 1
            """,
            (category_id, channel_id),
        )
        row = cur.fetchone()
        return row["price"] if row else None


def get_pending_placement_payment(listing_id: int, channel_id: int) -> Optional[dict]:
    """Незакрытая заявка на оплату размещения этого объявления в этом канале."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM payments
            WHERE listing_id = %s AND channel_id = %s
              AND kind = 'placement' AND status = 'pending'
            ORDER BY created_at DESC LIMIT 1
            """,
            (listing_id, channel_id),
        )
        return cur.fetchone()


def set_listing_channel_status(listing_id: int, channel_id: int, status: str) -> None:
    """Меняет статус объявления в одном канале (например, awaiting_payment)."""
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE listing_channels SET status = %s
            WHERE listing_id = %s AND channel_id = %s
            """,
            (status, listing_id, channel_id),
        )


def get_listing_channel_status(listing_id: int, channel_id: int) -> Optional[str]:
    with db_cursor() as cur:
        cur.execute(
            "SELECT status FROM listing_channels WHERE listing_id = %s AND channel_id = %s",
            (listing_id, channel_id),
        )
        row = cur.fetchone()
        return row["status"] if row else None


# ==================== Начисления и выплаты владельцам каналов ====================

def distribute_payment_to_channels(payment: dict) -> list[dict]:
    """Разносит подтверждённый платёж по каналам — из этого считается начисление.

    * размещение (`kind='placement'`): вся сумма в свой канал;
    * выделение: сумма делится поровну между каналами, где объявление
      опубликовано (по решению владельца), остаток от деления — последнему.

    Возвращает созданные записи. Идемпотентно: повторный вызов ничего не добавляет.
    """
    payment_id = payment["payment_id"]
    amount = payment.get("amount") or 0
    if payment.get("channel_id"):
        channels = [payment["channel_id"]]
    else:
        channels = get_published_channel_ids(payment["listing_id"])
    shares = split_amount(amount, len(channels))
    created: list[dict] = []
    for channel_id, share in zip(channels, shares):
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO payment_channels (payment_id, channel_id, amount)
                VALUES (%s, %s, %s)
                ON CONFLICT (payment_id, channel_id) DO NOTHING
                RETURNING payment_channel_id, channel_id, amount
                """,
                (payment_id, channel_id, share),
            )
            row = cur.fetchone()
            if row:
                created.append(row)
    if channels:
        logger.info(
            "Платёж #%s разнесён по каналам: %s",
            payment_id, ", ".join(f"{c} — {s}" for c, s in zip(channels, shares)),
        )
    else:
        logger.warning(
            "Платёж #%s (выделение) не разнесён: у объявления %s нет опубликованных каналов",
            payment_id, payment.get("listing_id"),
        )
    return created


def list_channel_accruals() -> list[dict]:
    """Начисления по каналам, которые ещё не вошли ни в одну выплату."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT pc.channel_id,
                   c.title, c.city, c.owner_user_id,
                   COALESCE(c.owner_share_percent, 100) AS owner_share_percent,
                   COALESCE(c.owner_tax_percent, 0) AS owner_tax_percent,
                   COALESCE(SUM(pc.amount), 0) AS accrued,
                   COUNT(DISTINCT pc.payment_id) AS payments_count
            FROM payment_channels pc
            JOIN payments p ON p.payment_id = pc.payment_id
            LEFT JOIN channels c ON c.channel_id = pc.channel_id
            WHERE p.status = 'succeeded' AND pc.payout_id IS NULL
            GROUP BY pc.channel_id, c.title, c.city, c.owner_user_id,
                     c.owner_share_percent, c.owner_tax_percent
            ORDER BY accrued DESC
            """
        )
        rows = cur.fetchall()
    for row in rows:
        row["breakdown"] = payout_breakdown(
            row.get("accrued"),
            int(row.get("owner_share_percent") or 100),
            int(row.get("owner_tax_percent") or 0),
        )
    return rows


def get_channel_accrual(channel_id: int) -> dict:
    """Сколько начислено каналу и не выплачено (сумма, число платежей, доля)."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(SUM(pc.amount), 0) AS accrued,
                   COUNT(DISTINCT pc.payment_id) AS payments_count
            FROM payment_channels pc
            JOIN payments p ON p.payment_id = pc.payment_id
            WHERE p.status = 'succeeded' AND pc.payout_id IS NULL
              AND pc.channel_id = %s
            """,
            (channel_id,),
        )
        row = cur.fetchone() or {"accrued": 0, "payments_count": 0}
        ch = get_channel(channel_id) or {}
        row["title"] = ch.get("title") or str(channel_id)
        row["city"] = ch.get("city") or ""
        row["owner_user_id"] = ch.get("owner_user_id")
        row["owner_share_percent"] = ch.get("owner_share_percent")
        if row["owner_share_percent"] is None:
            row["owner_share_percent"] = 100
        row["owner_tax_percent"] = ch.get("owner_tax_percent") or 0
        # Готовая разбивка: начислено → налог → база → доля владельца
        row["breakdown"] = payout_breakdown(
            row.get("accrued"), row["owner_share_percent"], row["owner_tax_percent"]
        )
        return row


def set_channel_owner_share(channel_id: int, percent: int) -> None:
    """Доля владельца канала в процентах от начислений (остальное — комиссия админа)."""
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET owner_share_percent = %s WHERE channel_id = %s",
            (percent, channel_id),
        )


def set_channel_owner_tax(channel_id: int, percent: int) -> None:
    """Налог, который удерживается из начислений ДО расчёта с владельцем.

    6% — когда владелец работает неофициально: все поступления приходят админу,
    он платит НПД со всей суммы, поэтому доля владельца считается уже без налога.
    0 — владелец оформлен и платит свои налоги сам.
    """
    percent = max(0, min(50, int(percent)))
    with db_cursor() as cur:
        cur.execute(
            "UPDATE channels SET owner_tax_percent = %s WHERE channel_id = %s",
            (percent, channel_id),
        )


def payout_breakdown(accrued, share_percent: int, tax_percent: int) -> dict:
    """Считает выплату владельцу: (начисления − налог) × долю владельца.

    Возвращает прозрачную разбивку, чтобы её можно было показать и админу,
    и владельцу канала: сколько начислено, сколько ушло на налог, какая база
    осталась и сколько получает владелец.
    """
    total = Decimal(str(accrued or 0)).quantize(Decimal("0.01"))
    tax = (total * Decimal(int(tax_percent)) / Decimal(100)).quantize(Decimal("0.01"))
    base = (total - tax).quantize(Decimal("0.01"))
    payout = (base * Decimal(int(share_percent)) / Decimal(100)).quantize(Decimal("0.01"))
    return {
        "accrued": total,
        "tax_percent": int(tax_percent),
        "tax": tax,
        "base": base,
        "share_percent": int(share_percent),
        "payout": payout,
        # Комиссия админа — остаток после выплаты владельцу
        "commission": (base - payout).quantize(Decimal("0.01")),
    }


def create_channel_payout(
    channel_id: int, percent: int, created_by: Optional[int], tax_percent: Optional[int] = None
) -> Optional[dict]:
    """Фиксирует выплату: считает сумму и помечает начисления выплаченными.

    Помечаем строки `payment_channels`, а не платежи: одно выделение может быть
    разнесено на несколько каналов, и выплата одному владельцу не должна закрывать
    начисление другому. Возвращает запись о выплате или None, если платить нечего.

    Формула: (начисления − налог канала) × доля владельца. Налог берётся из
    `channels.owner_tax_percent`, но вызывающий может передать его готовым —
    лишний запрос в БД внутри расчёта не нужен, если он уже прочитан.
    Выплата записывает ставку налога: через год видно, по какой считали.
    """
    percent = max(0, min(100, int(percent)))
    if tax_percent is None:
        channel = get_channel(channel_id) or {}
        tax_percent = (
            int(channel.get("owner_tax_percent") or 0) if isinstance(channel, dict) else 0
        )
    tax_percent = max(0, min(50, int(tax_percent)))
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT pc.payment_channel_id, pc.amount
            FROM payment_channels pc
            JOIN payments p ON p.payment_id = pc.payment_id
            WHERE pc.channel_id = %s AND pc.payout_id IS NULL AND p.status = 'succeeded'
            FOR UPDATE OF pc
            """,
            (channel_id,),
        )
        rows = cur.fetchall()
        if not rows:
            return None
        total = sum((row["amount"] for row in rows), Decimal("0"))
        breakdown = payout_breakdown(total, percent, tax_percent)
        to_pay = breakdown["payout"]
        payments_count = _count_payments(cur, channel_id)
        cur.execute(
            """
            INSERT INTO channel_payouts
                (channel_id, amount, owner_share_percent, payments_count, created_by,
                 tax_percent)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING payout_id, channel_id, amount, owner_share_percent,
                      payments_count, created_at, tax_percent
            """,
            (channel_id, to_pay, percent, payments_count, created_by, tax_percent),
        )
        payout = cur.fetchone()
        cur.execute(
            """
            UPDATE payment_channels SET payout_id = %s
            WHERE channel_id = %s AND payout_id IS NULL
            """,
            (payout["payout_id"], channel_id),
        )
        payout["gross"] = total
        payout["breakdown"] = breakdown
        return payout


def _count_payments(cur, channel_id: int) -> int:
    """Сколько разных платежей стоит за начислениями канала (для карточки выплаты)."""
    cur.execute(
        """
        SELECT COUNT(DISTINCT pc.payment_id) AS cnt
        FROM payment_channels pc
        JOIN payments p ON p.payment_id = pc.payment_id
        WHERE pc.channel_id = %s AND pc.payout_id IS NULL AND p.status = 'succeeded'
        """,
        (channel_id,),
    )
    row = cur.fetchone() or {}
    return int(row.get("cnt") or 0)


def get_channel_payout_totals(channel_id: int) -> dict:
    """Сколько уже выплачено каналу: сумма и число выплат.

    Нужно для статистики владельца: он должен видеть расчёты с админом даже тогда,
    когда денег ещё не было (нули, а не пустой экран).
    """
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS paid, COUNT(*) AS cnt
            FROM channel_payouts
            WHERE channel_id = %s
            """,
            (channel_id,),
        )
        row = cur.fetchone() or {}
        return {"paid": row.get("paid") or 0, "count": int(row.get("cnt") or 0)}


def list_channel_payouts(channel_id: int, limit: int = 10) -> list[dict]:
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM channel_payouts
            WHERE channel_id = %s
            ORDER BY created_at DESC LIMIT %s
            """,
            (channel_id, limit),
        )
        return cur.fetchall()