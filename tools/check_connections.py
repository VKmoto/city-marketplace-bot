"""Диагностика подключения к PostgreSQL и Redis.

Запуск локально или в консоли проекта на Amvera:

    python tools/check_connections.py

Скрипт читает DATABASE_URL и REDIS_URL из окружения (или из .env) и проходит
по шагам: формат DSN → DNS → TCP → аутентификация. Пароль нигде не печатается,
в выводе только хост, порт, имя БД и имя пользователя.
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TIMEOUT = 5.0

# Консоль Windows бывает в cp866/cp1251: не роняем диагностику из-за одного символа.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except Exception:
        pass


def load_env() -> None:
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(ROOT / ".env")
    except ImportError:
        print("(python-dotenv не установлен — читаю только переменные окружения)\n")


def parse(name: str, schemes: tuple[str, ...]) -> dict | None:
    """Шаг 1: разбор DSN. Возвращает части строки подключения."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        print(f"[1] {name}: НЕ ЗАДАНА")
        return None
    if raw != (os.getenv(name) or ""):
        print(f"[1] {name}: внимание — в значении лишние пробелы/переводы строк")

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in schemes:
        print(
            f"[1] {name}: ОШИБКА ФОРМАТА\n"
            f"    Схема должна быть {(' или '.join(s + '://' for s in schemes))}\n"
            f"    Похоже, вставлено голое имя хоста аддона Amvera — нужен полный DSN:\n"
            f"    {schemes[0]}://<user>:<password>@<host>:<port>/<dbname>"
        )
        return None
    if not parsed.hostname:
        print(f"[1] {name}: ОШИБКА ФОРМАТА — не указан хост")
        return None

    info = {
        "raw": raw,
        "scheme": parsed.scheme,
        "host": parsed.hostname,
        "port": parsed.port or (5432 if parsed.scheme.startswith("postgres") else 6379),
        "user": unquote(parsed.username) if parsed.username else None,
        "password_set": bool(parsed.password),
        "dbname": (parsed.path or "/").lstrip("/") or None,
    }
    print(
        f"[1] {name}: формат OK — схема {info['scheme']}, хост {info['host']}, "
        f"порт {info['port']}, пользователь {info['user']}, "
        f"база {info['dbname']}, пароль {'есть' if info['password_set'] else 'НЕ УКАЗАН'}"
    )
    return info


def check_dns(info: dict) -> bool:
    """Шаг 2: разрешается ли имя хоста."""
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(info["host"], info["port"], proto=socket.IPPROTO_TCP)}
        print(f"[2] DNS: {info['host']} -> {', '.join(sorted(addrs))}")
        return True
    except socket.gaierror as exc:
        print(
            f"[2] DNS: имя {info['host']} НЕ РАЗРЕШАЕТСЯ ({exc})\n"
            "    Что проверить:\n"
            "    - внутреннее имя amvera-<user>-cnpg-<имя_проекта_БД>-rw содержит имя проекта\n"
            "      КЛАСТЕРА БД, а не проекта бота — скопируйте его со страницы «Инфо» СУБД;\n"
            "    - кластер должен быть в статусе «PostgreSQL запущен» (остановленный\n"
            "      или неоплаченный кластер в DNS не отвечает);\n"
            "    - внутреннее имя работает только из проектов Amvera, из домашней сети\n"
            "      нужно внешнее доменное имя с типом POSTGRES."
        )
        return False


def check_tcp(info: dict) -> bool:
    """Шаг 3: открыт ли порт."""
    try:
        with socket.create_connection((info["host"], info["port"]), timeout=TIMEOUT):
            print(f"[3] TCP: порт {info['port']} открыт")
            return True
    except OSError as exc:
        print(f"[3] TCP: порт {info['port']} недоступен ({exc})")
        return False


def check_postgres(info: dict) -> bool:
    """Шаг 4: реальное подключение и вход в БД."""
    try:
        import psycopg2  # type: ignore
    except ImportError:
        print("[4] PostgreSQL: psycopg2 не установлен — пропускаю проверку входа")
        return False

    try:
        conn = psycopg2.connect(info["raw"], connect_timeout=int(TIMEOUT))
    except psycopg2.OperationalError as exc:
        text = str(exc).strip()
        hint = ""
        low = text.lower()
        if "password authentication failed" in low or "authentication" in low:
            hint = "    - неверный логин/пароль. Проверьте их на странице «Инфо» СУБД (регистр важен)."
        elif "does not exist" in low:
            hint = "    - такой базы или пользователя нет. Имена postgres зарезервированы,\n" \
                   "      если при создании кластера не включали Superuser Access."
        elif "ssl" in low:
            hint = "    - сервер требует SSL: добавьте ?sslmode=require к DATABASE_URL."
        elif "timeout" in low:
            hint = "    - сервер не ответил вовремя: кластер остановлен или сеть закрыта."
        print(f"[4] PostgreSQL: НЕ ПОДКЛЮЧИЛОСЬ\n    {text}\n{hint}")
        return False

    try:
        with conn.cursor() as cur:
            cur.execute("SELECT version(), current_database(), current_user")
            version, dbname, user = cur.fetchone()
        print(f"[4] PostgreSQL: подключение OK\n    сервер: {version.split(',')[0]}\n"
              f"    база: {dbname}, пользователь: {user}")
        return True
    finally:
        conn.close()


def check_redis(info: dict) -> bool:
    """Шаг 4 (Redis): подключение и PING."""
    try:
        import redis  # type: ignore
    except ImportError:
        print("[4] Redis: redis-py не установлен — пропускаю проверку")
        return False

    try:
        client = redis.from_url(
            info["raw"], socket_connect_timeout=TIMEOUT, socket_timeout=TIMEOUT
        )
        client.ping()
        print("[4] Redis: PING OK")
        return True
    except Exception as exc:  # noqa: BLE001
        hint = ""
        if info["user"] is None and not info["password_set"]:
            hint = "    - у Redis-аддона Amvera по умолчанию нет пароля: задайте его через\n" \
                   "      переменную REDIS_ARGS (--requirepass <пароль>) и укажите в URL."
        print(f"[4] Redis: НЕ ПОДКЛЮЧИЛОСЬ ({type(exc).__name__}: {exc})\n{hint}")
        return False


def check_max_api() -> bool:
    """Проверяет доступ до MAX Bot API — чаще всего падает именно проверка сертификата."""
    import json as _json
    import ssl as _ssl
    import urllib.error
    import urllib.request

    from utils.tls import build_ssl_context, ca_common_names

    print("\n=== MAX Bot API ===")
    host = os.getenv("MAX_API_BASE", "https://platform-api2.max.ru")
    parsed = urlparse(host)
    hostname = parsed.hostname or "platform-api2.max.ru"

    ctx = build_ssl_context()
    names = ca_common_names(ctx)
    ministries = [n for n in names if "Russian Trusted" in n]
    if ministries:
        print(f"[1] сертификаты Минцифры загружены: {', '.join(ministries)}")
    else:
        print(
            "[1] сертификаты Минцифры НЕ найдены в контексте\n"
            "    → положите russian_trusted_root_ca.pem в certs/ "
            "или укажите путь в EXTRA_CA_BUNDLE"
        )

    try:
        with socket.create_connection((hostname, 443), timeout=TIMEOUT) as raw:
            with ctx.wrap_socket(raw, server_hostname=hostname) as tls:
                print(f"[2] TLS до {hostname}: OK ({tls.version()})")
    except _ssl.SSLCertVerificationError as exc:
        print(
            f"[2] TLS до {hostname}: сертификат не проверен — {exc}\n"
            "    → это и есть ошибка 'unable to get local issuer certificate': "
            "нет корневого сертификата НУЦ Минцифры"
        )
        return False
    except OSError as exc:
        print(f"[2] TLS до {hostname}: нет соединения ({exc})")
        return False

    token = (os.getenv("MAX_BOT_TOKEN") or "").strip()
    if not token:
        print("[3] MAX_BOT_TOKEN не задан — запрос /me пропускаю")
        return True

    request = urllib.request.Request(
        f"{host.rstrip('/')}/me", headers={"Authorization": token}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=ctx) as resp:
            data = _json.load(resp)
        name = data.get("name") or data.get("username") or data.get("user_id") or "—"
        print(f"[3] GET /me: OK, бот: {name}")
        return True
    except urllib.error.HTTPError as exc:
        print(f"[3] GET /me: HTTP {exc.code} — проверьте MAX_BOT_TOKEN")
    except Exception as exc:  # noqa: BLE001
        print(f"[3] GET /me: {type(exc).__name__}: {exc}")
    return False


def check_yookassa() -> bool | None:
    """Проверяет реквизиты ЮKassa запросом `GET /v3/me` (денег не двигает).

    None — реквизиты не заданы (ручной режим подтверждения оплаты).
    """
    import base64
    import json as _json
    import urllib.error
    import urllib.request

    shop_id = (os.getenv("YOOKASSA_SHOP_ID") or "").strip()
    secret = (os.getenv("YOOKASSA_SECRET_KEY") or "").strip()
    provider = (os.getenv("PAYMENT_PROVIDER") or "").strip().lower()

    print("\n=== ЮKassa ===")
    if not (shop_id and secret):
        print("[1] YOOKASSA_SHOP_ID / YOOKASSA_SECRET_KEY не заданы — оплату подтверждает админ")
        return None
    if provider and provider != "yookassa":
        print(f"[1] PAYMENT_PROVIDER={provider}, а реквизиты ЮKassa заданы — проверьте, что это задумано")
    if not provider:
        print("[1] PAYMENT_PROVIDER не задан: бот считает это ЮKassa, но лучше указать явно")
    print(f"[2] shopId: {shop_id}")

    credentials = base64.b64encode(f"{shop_id}:{secret}".encode()).decode()
    request = urllib.request.Request(
        "https://api.yookassa.ru/v3/me", headers={"Authorization": f"Basic {credentials}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
            data = _json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            body = ""
            try:
                body = (exc.read() or b"").decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            print(f"[3] GET /v3/me: 401 — ключи не приняты\n    {body[:300]}")
            if "authentication type" in body.lower():
                print(
                    "    Похоже, ключ выпущен для другого API: «Секретный ключ» из шлюза\n"
                    "    ВЫПЛАТ (или OAuth-токен) для приёма платежей не подходит."
                )
            print(
                "    Что проверить:\n"
                "      • ключ выпущен в шлюзе ПРИЁМА ПЛАТЕЖЕЙ: магазин → Интеграция → Ключи API;\n"
                "      • shopId — число из карточки ТОГО ЖЕ магазина, что и ключ;\n"
                "      • у тестового магазина свои shopId и ключ;\n"
                "      • в значениях нет кавычек, пробелов и переводов строки."
            )
        else:
            print(f"[3] GET /v3/me: HTTP {exc.code}")
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"[3] GET /v3/me: {type(exc).__name__}: {exc}")
        return False

    mode = "ТЕСТОВЫЙ магазин" if data.get("test") else "боевой магазин"
    status = data.get("status") or data.get("account_status") or "—"
    account = data.get("account_id") or data.get("shop_id") or shop_id
    print(f"[3] GET /v3/me: OK — {mode}, статус {status}, аккаунт {account}")

    webhook_url = (os.getenv("WEBHOOK_URL") or "").strip().rstrip("/")
    if webhook_url:
        print(f"[4] в кабинете ЮKassa (Интеграция → HTTP-уведомления) укажите:")
        print(f"    {webhook_url}/payments/yookassa   события: payment.succeeded")
        print("    корень домена указывать нельзя: он отвечает 'bot is alive'")
    return True


def main() -> int:
    load_env()
    print("=== PostgreSQL ===")
    pg = parse("DATABASE_URL", ("postgresql", "postgres"))
    pg_ok = bool(pg) and check_dns(pg) and check_tcp(pg) and check_postgres(pg)

    print("\n=== Redis ===")
    if not (os.getenv("REDIS_URL") or "").strip():
        print("[1] REDIS_URL не задан — состояния FSM и счётчики хранятся в памяти процесса")
        print("    (допустимый режим для одного контейнера)")
        rd_ok = True
    else:
        rd = parse("REDIS_URL", ("redis", "rediss"))
        rd_ok = bool(rd) and check_dns(rd) and check_tcp(rd) and check_redis(rd)

    max_ok = check_max_api()
    yk_ok = check_yookassa()

    print("\n=== ИТОГ ===")
    print(f"PostgreSQL: {'OK' if pg_ok else 'ПРОБЛЕМА'}")
    print(f"Redis:      {'OK' if rd_ok else 'ПРОБЛЕМА'}")
    print(f"MAX Bot API:{' OK' if max_ok else ' ПРОБЛЕМА'}")
    print(f"ЮKassa:     {'не настроена (ручной режим)' if yk_ok is None else ('OK' if yk_ok else 'ПРОБЛЕМА')}")
    return 0 if (pg_ok and rd_ok and max_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
