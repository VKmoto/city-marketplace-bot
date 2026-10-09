"""Доверенные сертификаты для исходящих HTTPS-запросов.

MAX Bot API (`platform-api2.max.ru`) использует сертификат, выпущенный НУЦ Минцифры
России. Его корневого сертификата нет ни в `certifi`, ни в большинстве контейнеров —
поэтому запросы падают с

    SSLCertVerificationError: unable to get local issuer certificate

Корневой и промежуточный сертификаты лежат в каталоге `certs/` и добавляются в
SSL-контекст, которым пользуются клиенты MAX и платёжного провайдера.

Свой путь можно задать переменной `EXTRA_CA_BUNDLE` (файл или каталог) — например,
если сертификаты уже установлены в систему контейнера.
"""
import logging
import os
import ssl
from pathlib import Path
from typing import Optional

logger = logging.getLogger("bot.tls")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CA_DIR = PROJECT_ROOT / "certs"
_CA_SUFFIXES = (".pem", ".crt", ".cer")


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


def build_ssl_context(base: Optional[ssl.SSLContext] = None) -> ssl.SSLContext:
    """Системные доверенные центры плюс сертификаты из certs/ (или EXTRA_CA_BUNDLE)."""
    ctx = base if base is not None else ssl.create_default_context()
    for path in ca_files():
        try:
            ctx.load_verify_locations(cafile=str(path))
            logger.debug("Добавлен доверенный сертификат: %s", path.name)
        except (ssl.SSLError, OSError):
            logger.exception("Не удалось загрузить сертификат %s", path)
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
