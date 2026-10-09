"""Генерирует utils/root_ca.py из certs/russian_trusted_root_ca.pem.

Вшиваем корневой сертификат в код, чтобы TLS до MAX работал даже если каталог
certs/ не попал в сборку контейнера.
"""
import hashlib
import ssl
from pathlib import Path

PROJECT = Path(r"C:\Users\vkmot\Documents\city-marketplace-bot")
PEM_PATH = PROJECT / "certs" / "russian_trusted_root_ca.pem"
TARGET = PROJECT / "utils" / "root_ca.py"

pem = PEM_PATH.read_text().strip()
der = ssl.PEM_cert_to_DER_cert(pem)
sha256 = hashlib.sha256(der).hexdigest().upper()

body = f'''"""Корневой сертификат НУЦ Минцифры России, вшитый в код.

Отпечаток SHA-256: {sha256}
Источник: https://gu-st.ru/content/Other/doc/russian_trusted_root_ca.cer

Сертификат `platform-api2.max.ru` подписан этим центром, а в стандартных хранилищах
Python (`certifi`) и контейнеров его нет — без него запросы падают с
`CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`.

Файл сгенерирован из `certs/russian_trusted_root_ca.pem` скриптом
`tools/generate_root_ca.py`: правьте сертификат в `certs/` и перегенерируйте,
чтобы отпечаток в тестах и в коде совпадал.
"""

ROOT_CA_SHA256 = "{sha256}"

ROOT_CA_PEM = """\\
{pem}
"""
'''

TARGET.write_text(body, encoding="utf-8")
print(f"записан {TARGET} ({TARGET.stat().st_size} bytes), отпечаток {sha256}")
