"""Диагностика сети до нашего домена: где именно рвётся.

Запускать на проблемном устройстве (телефон не подойдёт — нужен компьютер) и
сравнивать две сети: Wi-Fi и мобильная точка доступа.

    python tools/net_diag.py
    python tools/net_diag.py market.example.ru

Что проверяем по порядку — DNS → TCP → TLS 1.2 → TLS 1.3 → HTTPS-запрос, и рядом
контрольный хост (amvera.ru, он заведомо живой). Если до контрольного всё
проходит, а до нашего домена рвётся на TLS — дело в пути до нашего IP, а не в самом
приложении.
"""
import socket
import ssl
import sys
import time

DEFAULT_HOST = "citymarketplacebot-vkmoto.msk1.amvera.tech"
CONTROL_HOST = "amvera.ru"


def _tls(host: str, max_version=None, timeout: float = 8.0) -> str:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if max_version is not None:
        ctx.maximum_version = max_version
        if ctx.minimum_version > max_version:
            ctx.minimum_version = max_version
    started = time.time()
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, 443))
        tcp_ms = (time.time() - started) * 1000
        secure = ctx.wrap_socket(sock, server_hostname=host)
        try:
            return f"TCP {tcp_ms:.0f} мс, TLS {secure.version()}, всего {(time.time() - started) * 1000:.0f} мс"
        finally:
            secure.close()
    except Exception as exc:  # noqa: BLE001 — диагностика, любые ошибки важны
        return f"ОШИБКА {type(exc).__name__} через {(time.time() - started) * 1000:.0f} мс"
    finally:
        sock.close()


def _https_get(host: str, path: str = "/", timeout: float = 8.0) -> str:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    started = time.time()
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, 443))
        secure = ctx.wrap_socket(sock, server_hostname=host)
        try:
            request = (
                f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                "User-Agent: net-diag\r\nConnection: close\r\n\r\n"
            )
            secure.sendall(request.encode())
            data = secure.recv(160)
            first_line = data.split(b"\r\n", 1)[0].decode("latin-1", "replace")
            return f"{first_line or 'пусто'} за {(time.time() - started) * 1000:.0f} мс"
        finally:
            secure.close()
    except Exception as exc:  # noqa: BLE001
        return f"ОШИБКА {type(exc).__name__} через {(time.time() - started) * 1000:.0f} мс"
    finally:
        sock.close()



def _raw_probe(host: str, timeout: float = 6.0) -> str:
    """Проверка «сервер вообще говорит?» — шлём мусор и ждём хоть один байт.

    Если TCP подключился, а в ответ на мусор не приходит даже короткий TLS-alert
    (7–9 байт), значит после рукопожатия TCP пакеты от сервера не доходят: это не
    MTU (alert прошёл бы) и не TLS-версия, а чёрная дыра на пути или фильтр по IP.
    """
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, 443))
        sock.sendall(b"GET / HTTP/1.1\r\nHost: probe\r\n\r\n")
        try:
            data = sock.recv(64)
            return f"ответил {len(data)} байт"
        except socket.timeout:
            return "тишина: TCP есть, ответа нет ни байта"
    except Exception as exc:  # noqa: BLE001
        return f"ОШИБКА {type(exc).__name__}"
    finally:
        sock.close()


def _dns(host: str) -> str:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
        addresses = sorted({item[4][0] for item in infos})
        return ", ".join(addresses) or "нет адресов"
    except Exception as exc:  # noqa: BLE001
        return f"ОШИБКА {type(exc).__name__}"


def report(host: str) -> None:
    print(f"== {host}")
    print(f"{'проверка':38} {host}")
    print("-" * 38 + " " + "-" * 40)
    print(f"{'DNS':38} {_dns(host)}")
    print(f"{'TLS 1.2 (максимум 1.2)':38} {_tls(host, ssl.TLSVersion.TLSv1_2)}")
    print(f"{'TLS по умолчанию (1.2/1.3)':38} {_tls(host)}")
    print(f"{'HTTPS GET /':38} {_https_get(host)}")
    print(f"{'HTTPS GET /api/miniapp/build':38} {_https_get(host, '/api/miniapp/build')}")
    print(f"{'мусор в 443 (ответит ли хоть чем-то)':38} {_raw_probe(host)}")
    print()
    print(f"Контроль: {CONTROL_HOST} (заведомо рабочий хост того же провайдера)")
    print(f"{'TLS по умолчанию':38} {_tls(CONTROL_HOST)}")
    print(f"{'HTTPS GET /':38} {_https_get(CONTROL_HOST)}")
    print()
    print("Как читать результат:")
    print("  • до контрольного хоста всё ок, а до нашего рвётся на TLS или HTTPS —")
    print("    проблема в пути до нашего адреса (ISP, DPI, MTU), а не в приложении;")
    print("  • TLS 1.2 проходит, а TLS 1.3 висит — тот самый случай с ТСПУ;")
    print("  • оба TLS висят, а TCP подключается — похоже на MTU или фильтр по IP;")
    print("  • DNS пустой или чужой адрес — вопрос к DNS провайдера или роутера.")


if __name__ == "__main__":
    hosts = sys.argv[1:] or [DEFAULT_HOST]
    for index, host in enumerate(hosts):
        report(host)
        if index < len(hosts) - 1:
            print()
    if len(hosts) == 1:
        print()
        print("Подсказка: можно передать несколько адресов сразу — например свой домен и")
        print("домены остальных приложений на Amvera. Если чужие домены открываются, а")
        print("наш нет — дело в конкретном инстансе, а не в сети.")
