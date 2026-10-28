"""Минимальный асинхронный клиент MAX Bot API.

Документация: https://dev.max.ru/docs-api
- Домен: platform-api2.max.ru
- Авторизация: заголовок Authorization: <access_token> (без префикса Bearer)
- message_id сообщения — это строка Message.body.mid
"""
import asyncio
import logging
from typing import Optional

import aiohttp

from config import MAX_API_BASE
from utils.tls import build_ssl_context

logger = logging.getLogger("bot.api")


def _image_mime(filename: str) -> str:
    """MIME изображения по расширению: MAX принимает фото только как image/*."""
    name = (filename or "").lower()
    if name.endswith((".png",)):
        return "image/png"
    if name.endswith((".webp",)):
        return "image/webp"
    if name.endswith((".heic", ".heif")):
        return "image/heic"
    return "image/jpeg"


def _extract_upload_token(data) -> Optional[str]:
    """Достаёт токен файла из ответа upload-хоста.

    Формат ответа у MAX разный по типам вложений: для файлов `{"token": ...}`,
    для изображений `{"photos": {"<url>": {"token": ...}}}`, иногда обёртка
    `{"files": [...]}`. Перебираем известные варианты, чтобы не зависеть от одного.
    """
    if not isinstance(data, dict):
        return None
    token = data.get("token")
    if isinstance(token, str) and token:
        return token
    for key in ("photos", "files", "file", "attachments"):
        nested = data.get(key)
        if isinstance(nested, dict):
            for value in nested.values():
                if isinstance(value, dict) and value.get("token"):
                    return str(value["token"])
        elif isinstance(nested, list):
            for value in nested:
                if isinstance(value, dict) and value.get("token"):
                    return str(value["token"])
    return None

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
                    code = data.get("code") if isinstance(data, dict) else None
                    logger.error("MAX API %s %s -> %s: %s", method, path, resp.status, data)
                    # Код нужен отдельно: по нему различают attachment.not.ready и прочее
                    return {
                        "error": message or code or f"http_{resp.status}",
                        "code": code,
                    }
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
    async def answer_callback(
        self,
        callback_id: str,
        text: Optional[str] = None,
        keyboard: Optional[dict] = None,
        notification: Optional[str] = None,
    ) -> bool:
        """Отвечает на нажатие кнопки: обновляет сообщение или показывает уведомление.

        MAX не умеет «просто подтвердить» нажатие: в теле обязателен `message` или
        `notification` (иначе `400 proto.payload: message or notification required`).

        `text` — заменить сообщение (с клавиатурой, если передана);
        `notification` — одноразовый всплывающий тост: исчезает через пару секунд,
        в истории чата не остаётся. Годится для коротких подтверждений вроде
        «сохранено», а не для того, что человеку нужно перечитать.

        Вызывать без `text` и без `notification` бессмысленно: запрос не уходит.
        """
        if not callback_id:
            return False
        body: dict = {}
        if text is not None:
            message: dict = {"text": text}
            if keyboard:
                message["attachments"] = [keyboard]
            body["message"] = message
        elif notification:
            body["notification"] = notification
        else:
            logger.debug("answer_callback без текста и уведомления — пропускаю")
            return False
        result = await self._request(
            "POST", "/answers", params={"callback_id": str(callback_id)}, json=body
        )
        ok = not result.get("error")
        if not ok:
            logger.debug("Ответ на callback %s не принят: %s", callback_id, result.get("error"))
        return ok

    async def upload_image(self, filename: str, content: bytes) -> Optional[dict]:
        """Загружает картинку и возвращает payload для вложения `{"token": ...}`.

        Нужно мини-приложению: фото приходит к нам из браузера, а публикуется
        постом в канал — значит его сначала надо залить в MAX. Тип загрузки
        именно `image`, иначе MAX не примет вложение как фотографию.
        """
        meta = await self._request("POST", "/uploads", params={"type": "image"})
        if meta.get("error"):
            logger.error("Не удалось получить ссылку для изображения %s: %s", filename, meta)
            return None
        token = await self._upload_file(meta, filename, content, mime=_image_mime(filename))
        if not token:
            return None
        # Ссылку из ответа на /uploads не сохраняем: это адрес приёмника, а не
        # картинки. Настоящая ссылка появится в ответе на отправку сообщения, и её
        # подхватит published_photo_urls().
        logger.info("Изображение %s загружено (токен %s символов)", filename, len(token))
        return {"token": token}

    async def send_file(
        self, user_id: int, filename: str, content: bytes, caption: str = ""
    ) -> bool:
        """Отправляет файл в личный чат: POST /uploads → загрузка → POST /messages.

        MAX не принимает файл напрямую в сообщении: сначала получаем ссылку
        (`/uploads?type=file`), затем заливаем содержимое multipart-полем `data`,
        а в `attachments[].payload` уходит **только токен** из ответа загрузки.

        Отправлять в payload весь ответ загрузки нельзя: лишние ключи MAX отвергает
        с `errors.process.attachment.file.not.processed` — на этом и упал первый
        живой бэкап.
        """
        meta = await self._request("POST", "/uploads", params={"type": "file"})
        if meta.get("error"):
            logger.error("Не удалось получить ссылку для файла %s: %s", filename, meta)
            return False

        token = await self._upload_file(meta, filename, content)
        if not token:
            return False
        logger.info(
            "Файл %s: загружен (токен %s символов), отправляю вложение",
            filename, len(token),
        )

        body: dict = {
            "text": caption or filename,
            "attachments": [{"type": "file", "payload": {"token": token}}],
        }
        resp = await self._post_message_with_attachment_retry(user_id, body, filename)
        if resp.get("error"):
            logger.error("MAX не принял файл %s: %s", filename, resp.get("error"))
            return False
        logger.info("Файл %s отправлен пользователю %s", filename, user_id)
        return True

    async def _post_message_with_attachment_retry(
        self, user_id: int, body: dict, filename: str
    ) -> dict:
        """Повторяет отправку, пока MAX обрабатывает вложение.

        После успешной загрузки MAX ещё несколько секунд готовит файл и отвечает
        на `/messages` ошибкой `attachment.not.ready`. Это не ошибка запроса:
        токен уже валиден, нужно подождать и повторить с ним же.
        """
        delays = (0.0, 0.5, 1.0, 2.0)
        resp: dict = {}
        for attempt, delay in enumerate(delays):
            if delay:
                await asyncio.sleep(delay)
            resp = await self._request(
                "POST", "/messages", params={"user_id": user_id}, json=body
            )
            error = str(resp.get("error") or "") + str(resp.get("code") or "")
            if "attachment.not.ready" not in error:
                return resp
            logger.info(
                "Файл %s ещё обрабатывается MAX (попытка %s из %s)",
                filename, attempt + 1, len(delays),
            )
        return resp

    async def _upload_file(
        self, meta: dict, filename: str, content: bytes, mime: str = "application/json"
    ) -> Optional[str]:
        """Заливает файл и возвращает его токен.

        Для типа `file` токен приходит в JSON-ответе загрузки (поле `token`).
        Если его там нет — пробуем взять токен из ответа `POST /uploads`.
        `mime` важен: изображения MAX принимает только с типом `image/*`.
        """
        token = meta.get("token") if isinstance(meta, dict) else None
        url = meta.get("url") if isinstance(meta, dict) else None
        if url:
            # Загрузка идёт на отдельный хост (fu.oneme.ru) — без нашего Authorization
            session = await self._get_session()
            form = aiohttp.FormData()
            form.add_field(
                "data", content, filename=filename, content_type=mime
            )
            try:
                async with session.post(url, data=form) as resp:
                    if resp.status >= 400:
                        logger.error(
                            "Загрузка файла %s отклонена: HTTP %s", filename, resp.status
                        )
                        return None
                    try:
                        data = await resp.json(content_type=None)
                    except Exception:
                        # Для части типов MAX отвечает не JSON (пусто или XML):
                        # тогда токен берём из ответа POST /uploads
                        raw = ""
                        try:
                            raw = await resp.text()
                        except Exception:
                            pass
                        logger.warning(
                            "Загрузка %s: ответ не JSON (%r), беру токен из /uploads",
                            filename, raw[:120],
                        )
                        data = {}
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.error("Ошибка загрузки файла %s: %s", filename, exc)
                return None
            token = _extract_upload_token(data) or token
            if not token:
                logger.error(
                    "Загрузка файла %s не вернула токен; ключи ответа: %s",
                    filename,
                    list(data.keys()) if isinstance(data, dict) else type(data).__name__,
                )
        return str(token) if token else None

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

    async def get_messages_result(self, message_ids) -> dict:
        """Сырой ответ GET /messages — для диагностики (там видно текст ошибки)."""
        ids = [str(mid) for mid in (message_ids or []) if mid]
        if not ids:
            return {"messages": []}
        return await self._request(
            "GET", "/messages", params={"message_ids": ",".join(ids)}
        )

    async def get_messages(self, message_ids) -> list[dict]:
        """Сообщения по их mid: нужны свежие ссылки на фото.

        MAX предупреждает, что ссылка на изображение живёт ограниченное время
        (в ответе бывает поле `expires`), поэтому держать её в базе бессмысленно —
        запрашиваем актуальную перед показом в мини-приложении.
        """
        result = await self.get_messages_result(message_ids)
        if "error" in result:
            logger.warning("get_messages failed: %s", result.get("error"))
            return []
        messages = result.get("messages")
        if not isinstance(messages, list):
            return []
        return [item for item in messages if isinstance(item, dict)]

    async def update_message_result(
        self, message_id, text, attachments=None, format: Optional[str] = None
    ) -> dict:
        """Редактирует сообщение и возвращает его тело (пустой словарь при ошибке).

        Тело нужно после правки: MAX присылает в ответе настоящие ссылки на вложения,
        и по ним мини-приложение показывает фото вместо заглушки.
        """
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
            return {}
        message = result.get("message")
        if isinstance(message, dict):
            return message
        return {"mid": str(message_id)}

    async def update_message(
        self, message_id, text, attachments=None, format: Optional[str] = None
    ) -> bool:
        """Редактирует сообщение бота. message_id — строка Message.body.mid."""
        return bool(await self.update_message_result(message_id, text, attachments, format))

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
        "👇 Кнопки ниже откроют бота. В нём нажми «Начать» — и выбери нужный раздел.\n"
        "Если мини-приложение не открылось, подать объявление можно и в боте: "
        "кнопка «Подать объявление» в его меню делает то же самое, по шагам."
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
