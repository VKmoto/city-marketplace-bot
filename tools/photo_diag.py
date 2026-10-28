"""Диагностика фото объявления: что MAX отдаёт про его посты.

Запуск (нужны те же переменные окружения, что у бота):

    python tools/photo_diag.py 123

Печатает id сообщений объявления, ключи вложений и то, что видит наша логика:
сколько ссылок нашли по токену и сколько всего. По этому видно, почему в
мини-приложении заглушка вместо фото, хотя в канале картинка есть.
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import BOT_TOKEN  # noqa: E402
from database import init_db  # noqa: E402
from handlers.miniapp_api import _message_body  # noqa: E402
from max_api import MaxAPI  # noqa: E402
from models import get_listing_mids, get_listing_photos  # noqa: E402
from utils.common import photo_display_url, published_photo_urls  # noqa: E402


def _short(value, limit: int = 300) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "…"


async def main(listing_id: int) -> None:
    init_db()
    api = MaxAPI(BOT_TOKEN)
    try:
        photos = get_listing_photos(listing_id)
        mids = get_listing_mids([listing_id]).get(listing_id, [])
        print(f"объявление {listing_id}: фото в базе {len(photos)}, mid {mids}")
        for index, payload in enumerate(photos):
            print(f"  фото {index}: {_short(payload)}")

        if not mids:
            print("у объявления нет опубликованных постов — ссылку взять неоткуда")
            return

        result = await api.get_messages_result(mids)
        if isinstance(result, dict) and "error" in result:
            print("MAX ответил ошибкой:", result.get("error"))
        messages = result.get("messages") if isinstance(result, dict) else None
        print(f"сообщений от MAX: {len(messages or [])}")

        for message in messages or []:
            if not isinstance(message, dict):
                continue
            body = _message_body(message)
            print("  mid:", body.get("mid"))
            print("  ключи:", sorted(body)[:10])
            for attachment in body.get("attachments") or []:
                if not isinstance(attachment, dict):
                    continue
                payload = attachment.get("payload")
                print(
                    f"  вложение {attachment.get('type')}: "
                    f"url={photo_display_url(payload)!r} payload={_short(payload)}"
                )
            found = published_photo_urls(message)
            print(f"  ссылок по токену: {len(found)}")
    finally:
        await api.close()


if __name__ == "__main__":
    if len(sys.argv) < 2 or not sys.argv[1].isdigit():
        print("использование: python tools/photo_diag.py <listing_id>")
        raise SystemExit(2)
    asyncio.run(main(int(sys.argv[1])))
