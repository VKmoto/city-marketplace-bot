"""Проверка секрета вебхука MAX. Должна вызываться ДО любой бизнес-логики."""
import hmac
import logging
from aiohttp import web
from config import WEBHOOK_SECRET

logger = logging.getLogger("bot.security")


def verify_webhook_request(request: web.Request) -> bool:
    """
    Проверяет заголовок X-Max-Bot-Api-Secret.
    Использует hmac.compare_digest для защиты от timing-атак.
    """
    incoming = request.headers.get("X-Max-Bot-Api-Secret", "")
    if not incoming:
        logger.warning("Отклонён запрос без X-Max-Bot-Api-Secret от %s", request.remote)
        return False
    if not hmac.compare_digest(incoming, WEBHOOK_SECRET):
        logger.warning("Отклонён запрос с неверным секретом от %s", request.remote)
        return False
    return True