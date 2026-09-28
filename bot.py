"""
Точка входа. aiohttp-сервер + вебхук от MAX + фоновые задачи.
"""
import asyncio
import logging
from aiohttp import web
from config import BOT_TOKEN, WEBHOOK_URL, WEBHOOK_SECRET, PORT, ADMIN_USER_ID
from database import init_db
from middlewares.webhook_secret import verify_webhook_request
from middlewares.rate_limiter import is_rate_limited
from max_api import MaxAPI

logger = logging.getLogger("bot")


async def handle_webhook(request: web.Request) -> web.Response:
    if not verify_webhook_request(request):
        return web.Response(status=401, text="unauthorized")
    try:
        update = await request.json()
    except Exception:
        return web.Response(status=400, text="bad json")

    user_id = _extract_user_id(update)
    if user_id and is_rate_limited(user_id, action="callback", max_requests=15, window_seconds=30):
        logger.warning("Rate limit для user_id=%s", user_id)
        return web.Response(status=200, text="ok")

    asyncio.create_task(dispatch_update(update, request.app["max_api"]))
    return web.Response(status=200, text="ok")


def _extract_user_id(update: dict):
    for path in (("callback", "user", "user_id"), ("message", "sender", "user_id")):
        node = update
        try:
            for key in path:
                node = node[key]
            return int(node)
        except (KeyError, TypeError, ValueError):
            continue
    return None


async def dispatch_update(update: dict, api: MaxAPI) -> None:
    try:
        if "callback" in update:
            from handlers import router
            await router.handle_callback(update["callback"], api)
        elif "message" in update:
            from handlers import router
            await router.handle_message(update["message"], api)
        elif "bot_started" in update:
            from handlers import menu
            await menu.on_bot_started(update, api)
        else:
            logger.debug("Апдейт: %s", list(update.keys()))
    except Exception:
        logger.exception("Ошибка обработки апдейта")


async def on_startup(app: web.Application) -> None:
    logger.info("Старт приложения...")
    init_db()
    api = MaxAPI(BOT_TOKEN)
    app["max_api"] = api

    webhook_full = f"{WEBHOOK_URL.rstrip('/')}/webhook"
    ok = await api.set_webhook(webhook_full, WEBHOOK_SECRET)
    logger.info("Вебхук %s: %s", webhook_full, "OK" if ok else "FAIL")

    asyncio.create_task(_periodic_cleanup())
    if ADMIN_USER_ID:
        asyncio.create_task(_hourly_summary(api, ADMIN_USER_ID))


async def on_shutdown(app: web.Application) -> None:
    api = app.get("max_api")
    if api:
        await api.close()


async def _periodic_cleanup() -> None:
    from models import autodelete_old_listings
    while True:
        try:
            await asyncio.sleep(24 * 60 * 60)
            n = autodelete_old_listings()
            logger.info("Автоудаление: %s", n)
        except Exception:
            logger.exception("Ошибка автоудаления")


async def _hourly_summary(api: MaxAPI, admin_id: int) -> None:
    """Раз в час присылает админу сводку по очереди модерации."""
    from models import get_pending_count_all, get_active_channels, get_pending_listings_count
    while True:
        try:
            await asyncio.sleep(60 * 60)
            channels = get_active_channels()
            lines = ["📊  Сводка за час:",
            f"⏳ На модерации всего: {get_pending_count_all()}",
            "",
            "Открыть панель — нажми кнопку ниже.",
            ]
            from keyboards import inline_kb
            await api.send_message(
                user_id=admin_id,
                text="\n".join(lines),
                attachments=[inline_kb([[("👑  Открыть админ-панель", "admin_open")]])],
            )

            total = 0
            for ch in channels:
                cnt = get_pending_listings_count(ch["channel_id"])
                if cnt:
                    lines.append(f"• {ch['title']}: {cnt}")
                    total += cnt
            if total == 0:
                lines.append("Очередь пуста ✅")
            await api.send_message(user_id=admin_id, text="\n".join(lines))
        except Exception:
            logger.exception("Ошибка сводки")


def create_app() -> web.Application:
    app = web.Application()
    app.router.add_post("/webhook", handle_webhook)
    app.router.add_get("/", lambda r: web.Response(text="bot is alive"))
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    app = create_app()
    web.run_app(app, host="0.0.0.0", port=PORT)