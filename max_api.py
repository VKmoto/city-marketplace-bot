"""Минимальный асинхронный клиент MAX Bot API."""
import logging
from typing import Optional
import aiohttp
from config import MAX_API_BASE

logger = logging.getLogger("bot.api")


class MaxAPI:
    def __init__(self, token: str):
        self.token = token
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=aiohttp.ClientTimeout(total=15),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        session = await self._get_session()
        url = f"{MAX_API_BASE}{path}"
        try:
            async with session.request(method, url, **kwargs) as resp:
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = {}
                if resp.status >= 400:
                    logger.error("MAX API %s %s -> %s: %s", method, path, resp.status, data)
                return data if isinstance(data, dict) else {"data": data}
        except aiohttp.ClientError as e:
            logger.exception("MAX API request error: %s", e)
            return {"error": str(e)}
        except Exception as e:
            logger.exception("MAX API unexpected error: %s", e)
            return {"error": str(e)}

    # === Сообщения ===
    async def send_message(self, chat_id=None, user_id=None, text="", attachments=None):
        params = {}
        if chat_id is not None:
            params["chat_id"] = chat_id
        elif user_id is not None:
            params["user_id"] = user_id
        body = {"text": text}
        if attachments:
            body["attachments"] = attachments
        return await self._request("POST", "/messages", params=params, json=body)

    async def update_message(self, message_id, text, attachments=None):
        body = {"text": text}
        if attachments is not None:
            body["attachments"] = attachments
        return await self._request("PUT", "/messages", params={"message_id": message_id}, json=body)

    async def delete_message(self, message_id):
        return await self._request("DELETE", "/messages", params={"message_id": message_id})

    # === Вебхуки ===
    async def set_webhook(self, url: str, secret: str) -> bool:
        body = {
            "url": url,
            "update_types": ["message_created", "message_callback", "bot_started"],
            "secret": secret,
        }
        result = await self._request("POST", "/subscriptions", json=body)
        return "error" not in result

    async def delete_webhook(self):
        return await self._request("DELETE", "/subscriptions")

    async def get_me(self):
        return await self._request("GET", "/me")

    # === Чат ===
    async def leave_chat(self, chat_id: int) -> dict:
        return await self._request("DELETE", f"/chats/{chat_id}/members/me")

    async def pin_message(self, chat_id: int, message_id, notify: bool = True) -> dict:
        """Закрепляет сообщение. Бот должен быть админом канала."""
        return await self._request(
            "PUT",
            f"/chats/{chat_id}/pin",
            json={"message_id": str(message_id), "notify": notify},
        )

    async def unpin_message(self, chat_id: int) -> dict:
        return await self._request("DELETE", f"/chats/{chat_id}/pin")

    # === Шапка канала ===
    async def publish_channel_header(self, chat_id: int, keyboard: dict) -> dict:
        """Публикует шапку с кнопками в канал."""
        return await self.send_message(
            chat_id=chat_id,
            text=(
                "Добро пожаловать в городскую барахолку!\n\n"
                "«Подать объявление» — разместить своё объявление.\n"
                "«Каталог» — посмотреть, что продают рядом."
            ),
            attachments=[keyboard],
        )

    async def pin_message(self, chat_id: int, message_id: str, notify: bool = True) -> dict:
        """
        Закрепляет сообщение в канале или чате.
        Бот должен быть администратором.
        """
        return await self._request(
            "PUT",
            f"/chats/{chat_id}/pin",
            json={"message_id": message_id, "notify": notify},
        )