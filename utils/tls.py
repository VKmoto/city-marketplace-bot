"""Доверенные сертификаты для исходящих HTTPS-запросов.

MAX Bot API (`platform-api2.max.ru`) использует сертификат, выпущенный НУЦ Минцифры
России. Его корневого сертификата нет ни в `certifi`, ни в большинстве контейнеров —
поэтому запросы падают с

    SSLCertVerificationError: unable to get local issuer certificate

Корневой сертификат **вшит в код** (`utils/root_ca.py`), поэтому исправление работает
даже если каталог `certs/` не попал в сборку. Дополнительно подхватываются файлы из
`certs/` или из пути `EXTRA_CA_BUNDLE` (файл или каталог) — например, если сертификаты
Минцифры уже установлены в системе контейнера.
"""
import logging
import os
import socket
import ssl
from pathlib import Path
from typing import Optional

from config import TLS_MAX_VERSION
from utils.root_ca import ROOT_CA_PEM

logger = logging.getLogger("bot.tls")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CA_DIR = PROJECT_ROOT / "certs"
_CA_SUFFIXES = (".pem", ".crt", ".cer")
_logged_once = False


def ca_files() -> list[Path]:
    """Дополнительные сертификаты: из EXTRA_CA_BUNDLE или из каталога certs/."""
    raw = (os.getenv("EXTRA_CA_BUNDLE") or "").strip()
    paths: list[Path] = []
    if raw:
        target = Path(raw)
        if target.is_dir():
            paths = sorted(p for p in target.iterdir() if p.suffix.lower() in _CA_SUFFIXES)
        elif target.is_file():
            paths = [target]
        else:
            logger.warning("EXTRA_CA_BUNDLE указывает на несуществующий путь: %s", raw)
    elif DEFAULT_CA_DIR.is_dir():
        paths = sorted(p for p in DEFAULT_CA_DIR.iterdir() if p.suffix.lower() in _CA_SUFFIXES)
    return paths


_VERSIONS = {
    "1.2": ssl.TLSVersion.TLSv1_2,
    "tls1.2": ssl.TLSVersion.TLSv1_2,
    "tlsv1_2": ssl.TLSVersion.TLSv1_2,
    "1.3": ssl.TLSVersion.TLSv1_3,
    "tls1.3": ssl.TLSVersion.TLSv1_3,
    "tlsv1_3": ssl.TLSVersion.TLSv1_3,
}


def max_version_from_env() -> Optional[ssl.TLSVersion]:
    """Верхняя граница версии TLS для наших исходящих соединений.

    Зачем: на маршрутах через ТСПУ TLS 1.3 иногда «ломается» непредсказуемо, и
    handshake обрывается. Прижать наши клиентские соединения к 1.2 — единственное,
    что мы можем сделать со своей стороны: входящий TLS терминирует хостинг, и версию
    для входящих задаёт только он.

    Значение `TLS_MAX_VERSION`: `1.2` (по умолчанию), `1.3`, `default`/`off` —
    не ограничивать (тогда действует выбор библиотеки, обычно 1.3).
    """
    raw = (TLS_MAX_VERSION or "1.2").strip().lower()
    if raw in ("", "default", "off", "auto", "lib"):
        return None
    version = _VERSIONS.get(raw)
    if version is None:
        logger.warning(
            "TLS_MAX_VERSION=%r не распознан — использую 1.2 (допустимо: 1.2, 1.3, default)",
            raw,
        )
        return ssl.TLSVersion.TLSv1_2
    return version


def build_ssl_context(base: Optional[ssl.SSLContext] = None) -> ssl.SSLContext:
    """Системные доверенные центры + вшитый корневой сертификат Минцифры + certs/."""
    global _logged_once
    ctx = base if base is not None else ssl.create_default_context()

    limit = max_version_from_env()
    if limit is not None:
        try:
            ctx.maximum_version = limit
            if ctx.minimum_version > limit:
                ctx.minimum_version = limit
        except (ValueError, ssl.SSLError):
            logger.exception("Не удалось ограничить версию TLS значением %s", limit)

    bundled_ok = True
    try:
        ctx.load_verify_locations(cadata=ROOT_CA_PEM)
    except ssl.SSLError:
        bundled_ok = False
        logger.exception("Не удалось загрузить вшитый корневой сертификат НУЦ Минцифры")

    extra: list[str] = []
    for path in ca_files():
        try:
            ctx.load_verify_locations(cafile=str(path))
            extra.append(path.name)
        except (ssl.SSLError, OSError):
            logger.exception("Не удалось загрузить сертификат %s", path)

    if not _logged_once:
        _logged_once = True
        limit_name = (
            "не ограничена" if limit is None else limit.name.replace("TLSv", "TLS ")
        )
        logger.info(
            "Доверенные сертификаты: вшитый корневой НУЦ Минцифры %s%s; максимум TLS: %s",
            "загружен" if bundled_ok else "НЕ ЗАГРУЖЕН",
            f", дополнительно: {', '.join(extra)}" if extra else "",
            limit_name,
        )
    return ctx


def ca_common_names(ctx: Optional[ssl.SSLContext] = None) -> list[str]:
    """CN загруженных сертификатов — для диагностики (например, есть ли Минцифры)."""
    ctx = ctx if ctx is not None else build_ssl_context()
    names: list[str] = []
    for cert in ctx.get_ca_certs():
        for rdn in cert.get("subject") or ():
            for key, value in rdn:
                if key == "commonName":
                    names.append(value)
    return sorted(set(names))


def check_max_api_tls(
    host: str = "platform-api2.max.ru", timeout: float = 10.0
) -> tuple[bool, str]:
    """Проверяет TLS до MAX Bot API нашими сертификатами.

    Возвращает (успех, пояснение). Вызывается при старте, чтобы в логе было видно,
    работает ли проверка сертификата, — это самая частая причина «вебхук: FAIL».
    """
    ctx = build_ssl_context()
    try:
        with socket.create_connection((host, 443), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                return True, f"{host}: TLS {tls.version()} — сертификат проверен"
    except ssl.SSLCertVerificationError as exc:
        loaded = ", ".join(ca_common_names(ctx)[:5])
        return False, (
            f"сертификат {host} не проверен ({exc}). "
            f"Загруженные центры: {loaded or 'нет'}. "
            "Если среди них нет Russian Trusted Root CA — развёрнут старый код"
        )
    except OSError as exc:
        return False, f"нет соединения с {host}:443 ({exc})"
