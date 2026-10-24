"""Минимальный асинхронный клиент MAX Bot API.

Документация: https://dev.max.ru/docs-api
- Домен: platform-api2.max.ru
- Авторизация: заголовок Authorization: <access_token> (без префикса Bearer)
- message_id сообщения — это строка Message.body.mid
"""
import asyncio
import logging
import time
from typing import Optional

import aiohttp

from config import MAX_API_BASE
from utils.tls import build_ssl_context

logger = logging.getLogger("bot.api")

# Не чаще двух ответов на callback в секунду (лимит MAX). Ключ — диалог/канал,
# но callback_id уникален на нажатие, поэтому ограничиваем по времени последнего
# ответа на весь процесс: для одного человека это и есть «в тот же диалог».
_ANSWER_MIN_INTERVAL = 0.5
_last_answer_at = 0.0


def _answer_guard(_callback_id: str) -> bool:
    """Пропускает ответ, если с прошлого прошло больше 0.5 с."""
    global _last_answer_at
    now = time.monotonic()
    if now - _last_answer_at < _ANSWER_MIN_INTERVAL:
        return False
    _last_answer_at = now
    return True

# События, на которые подписываемся.
# bot_added/dialog_cleared/chat_title_changed нужны, чтобы не просить у людей id:
# chat_id канала приходит в событии, а очистка диалога сбрасывает состояние экрана.
WEBHOOK_UPDATE_TYPES = [
    "message_created",
    "message_callback",
    "bot_started",
    "bot_added",
    "bot_removed",
    "chat_title_changed",
    "dialog_cleared",
]


class MaxAPI:
    def __init__(self, token: str):
        self.token = token
        self._session: Optional[aiohttp.ClientSession] = None
        self._bot_username: str = ""

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"Authorization": self.token},
                timeout=aiohttp.ClientTimeout(total=15),
                # MAX использует сертификат НУЦ Минцифры: без него проверка TLS падает
                connector=aiohttp.TCPConnector(ssl=build_ssl_context()),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request_once(self, method: str, path: str, **kwargs) -> dict:
        session = await self._get_session()
        url = f"{MAX_API_BASE}{path}"
        try:
            async with session.request(method, url, **kwargs) as resp:
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = {}
                if resp.status >= 500:
                    return {"error": f"http_{resp.status}", "_retryable": True}
                if resp.status >= 400:
                    message = data.get("message") if isinstance(data, dict) else None
                    logger.error("MAX API %s %s -> %s: %s", method, path, resp.status, data)
                    return {"error": message or f"http_{resp.status}"}
                if isinstance(data, dict):
                    return data
                return {"data": data}
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            logger.warning("MAX API request error (%s %s): %s", method, path, e)
            return {"error": str(e), "_retryable": True}

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        """Выполняет запрос с одним ретраем на сетевые ошибки и 5xx."""
        result = await self._request_once(method, path, **kwargs)
        if result.get("_retryable"):
            result.pop("_retryable", None)
            await asyncio.sleep(0.5)
            result = await self._request_once(method, path, **kwargs)
            result.pop("_retryable", None)
        return result

    # === Callback ===
    async def answer_callback(self, callback_id: str) -> bool:
        """Подтверждает нажатие кнопки: MAX сразу снимает «ожидание» у пользователя.

        Без этого запроса приложение держит кнопку в состоянии «нажата, жду ответа»
        и второе нажатие доходит только после того, как мы отредактируем сообщение —
        отсюда «срабатывает со второго-третьего раза». Лимит MAX — не более двух
        ответов в секунду на диалог, поэтому вызовы притормаживаются по времени
        последнего ответа (см. `_answer_guard`).
        """
        if not callback_id:
            return False
        if not _answer_guard(str(callback_id)):
            return False
        result = await self._request(
            "POST", "/answers", params={"callback_id": str(callback_id)}
        )
        ok = not result.get("error")
        if not ok:
            logger.debug("Ответ на callback %s не принят: %s", callback_id, result.get("error"))
        return ok

    async def send_file(
        self, user_id: int, filename: str, content: bytes, caption: str = ""
    ) -> bool:
        """Отправляет файл в личный чат: POST /uploads → загрузка → POST /messages.

        MAX не принимает файл напрямую в сообщении: сначала получаем ссылку
        (`/uploads?type=file`), затем заливаем содержимое multipart-полем `data`,
        а ответ загрузки кладём в `attachments[].payload`.
        """
        meta = await self._request("POST", "/uploads", params={"type": "file"})
        if meta.get("error"):
            logger.error("Не удалось получить ссылку для файла %s: %s", filename, meta)
            return False

        payload = await self._upload_file(meta, filename, content)
        if not payload:
            return False

        body: dict = {
            "text": caption or filename,
            "attachments": [{"type": "file", "payload": payload}],
        }
        resp = await self._request(
            "POST", "/messages", params={"user_id": user_id}, json=body
        )
        if resp.get("error"):
            logger.error("MAX не принял файл %s: %s", filename, resp.get("error"))
            return False
        logger.info("Файл %s отправлен пользователю %s", filename, user_id)
        return True

    async def _upload_file(self, meta: dict, filename: str, content: bytes) -> Optional[dict]:
        """Заливает содержимое по ссылке из `/uploads` и возвращает payload вложения."""
        url = meta.get("url")
        if url:
            # Загрузка идёт на отдельный хост (fu.oneme.ru) — без нашего Authorization
            session = await self._get_session()
            form = aiohttp.FormData()
            form.add_field(
                "data", content, filename=filename, content_type="application/json"
            )
            try:
                async with session.post(url, data=form) as resp:
                    if resp.status >= 400:
                        logger.error(
                            "Загрузка файла %s отклонена: HTTP %s", filename, resp.status
                        )
                        return None
                    data = await resp.json(content_type=None)
                    if isinstance(data, dict) and data:
                        return data
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.error("Ошибка загрузки файла %s: %s", filename, exc)
                return None
        token = meta.get("token")
        return {"token": token} if token else None

    # === Сообщения ===
    async def send_message(
        self, chat_id=None, user_id=None, text="", attachments=None, format: Optional[str] = None
    ):
        params = {}
        if chat_id is not None:
            params["chat_id"] = chat_id
        elif user_id is not None:
            params["user_id"] = user_id
        body: dict = {"text": text}
        if format:
            body["format"] = format
        if attachments:
            body["attachments"] = attachments
        return await self._request("POST", "/messages", params=params, json=body)

    async def update_message(
        self, message_id, text, attachments=None, format: Optional[str] = None
    ) -> bool:
        """Редактирует сообщение бота. message_id — строка Message.body.mid."""
        body: dict = {"text": text}
        if format:
            body["format"] = format
        if attachments is not None:
            body["attachments"] = attachments
        result = await self._request(
            "PUT", "/messages", params={"message_id": str(message_id)}, json=body
        )
        if "error" in result:
            logger.warning("update_message(%s) failed: %s", message_id, result.get("error"))
            return False
        return True

    async def delete_message(self, message_id) -> bool:
        result = await self._request(
            "DELETE", "/messages", params={"message_id": str(message_id)}
        )
        if "error" in result:
            logger.warning("delete_message(%s) failed: %s", message_id, result.get("error"))
            return False
        return True

    # === Вебхуки ===
    async def set_webhook(self, url: str, secret: str) -> bool:
        body = {
            "url": url,
            "update_types": WEBHOOK_UPDATE_TYPES,
            "secret": secret,
        }
        result = await self._request("POST", "/subscriptions", json=body)
        # MAX отвечает 200 и телом {"success": bool, "message": str}:
        # отсутствие ключа "error" ещё не означает, что подписка создана.
        if "error" in result:
            logger.error("Не удалось зарегистрировать вебхук: %s", result.get("error"))
            return False
        if result.get("success") is False:
            logger.error("MAX отклонил регистрацию вебхука: %s", result.get("message"))
            return False
        return True

    async def delete_webhook(self):
        return await self._request("DELETE", "/subscriptions")

    async def delete_subscription(self, url: str):
        """Удаляет конкретную подписку по её URL (DELETE /subscriptions?url=...)."""
        return await self._request("DELETE", "/subscriptions", params={"url": url})

    async def get_subscriptions(self) -> dict:
        """Текущие подписки на вебхук (GET /subscriptions).

        Нужно, чтобы видеть в логе реальное состояние: MAX может снять подписку
        после серии неудачных доставок, и тогда бот молчит без ошибок.
        """
        return await self._request("GET", "/subscriptions")

    async def get_me(self):
        return await self._request("GET", "/me")

    async def get_username(self) -> str:
        """@username бота (кэшируется) — нужен для ссылок «открыть бота» в каналах.

        Ошибку сети не пробрасываем: без ссылки пост должен всё равно опубликоваться.
        """
        if not self._bot_username:
            try:
                me = await self._request("GET", "/me")
                self._bot_username = str((me or {}).get("username") or "")
            except Exception:
                logger.exception("Не удалось получить username бота")
                return ""
        return self._bot_username

    async def bot_link(self) -> str:
        """Ссылка на чат с ботом: https://max.ru/<username>."""
        username = await self.get_username()
        return f"https://max.ru/{username}" if username else ""

    # === Чат ===
    async def get_chat(self, chat_id: int) -> dict:
        """Информация о чате или канале: title и тип (GET /chats/{chatId})."""
        return await self._request("GET", f"/chats/{chat_id}")

    async def leave_chat(self, chat_id: int) -> dict:
        return await self._request("DELETE", f"/chats/{chat_id}/members/me")

    async def pin_message(self, chat_id: int, message_id, notify: bool = True) -> dict:
        """Закрепляет сообщение. Бот должен быть админом чата/канала."""
        return await self._request(
            "PUT",
            f"/chats/{chat_id}/pin",
            json={"message_id": str(message_id), "notify": notify},
        )

    async def unpin_message(self, chat_id: int) -> dict:
        return await self._request("DELETE", f"/chats/{chat_id}/pin")

    # === Шапка канала ===
    CHANNEL_HEADER_TEXT = (
        "Добро пожаловать в городскую барахолку!\n\n"
        "«Подать объявление» — разместить своё объявление.\n"
        "«Каталог» — посмотреть, что продают рядом.\n\n"
        "👇 Кнопки ниже откроют бота. В нём нажми «Начать» — и выбери нужный раздел."
    )

    async def get_pinned_message(self, chat_id: int) -> dict:
        """Закреплённое сообщение канала (нужно, чтобы обновить шапку)."""
        return await self._request("GET", f"/chats/{chat_id}/pin")

    async def publish_channel_header(self, chat_id: int, keyboard: dict) -> dict:
        """Публикует шапку с кнопками в канал.

        Текст объясняет, что кнопки открывают бота: люди боятся нажимать то,
        что не описано, и не понимают, почему «ничего не произошло».
        """
        return await self.send_message(
            chat_id=chat_id,
            text=self.CHANNEL_HEADER_TEXT,
            attachments=[keyboard],
        )
