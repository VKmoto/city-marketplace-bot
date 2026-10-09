"""Тесты доверенных сертификатов: MAX API падал без корневого сертификата Минцифры."""
import asyncio
import hashlib
import ssl
from pathlib import Path

import max_api
from utils import tls

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CERTS = PROJECT_ROOT / "certs"

# Отпечатки официальных сертификатов НУЦ Минцифры (см. certs/README.md):
# если файл подменят или повредят, тест это покажет.
ROOT_CA_SHA256 = "D26D2D0231B7C39F92CC738512BA54103519E4405D68B5BD703E9788CA8ECF31"
SUB_CA_SHA256 = "BBBDE2103E790B999EC62BD03CF625A5A2E7C316E10AFE6A490EEDEAD8B3FD9B"


def _run(coro):
    return asyncio.run(coro)


def _fingerprint(path: Path) -> str:
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(path.read_text())).hexdigest().upper()


# ==================== Сами сертификаты ====================

def test_certificates_are_in_place():
    assert (CERTS / "russian_trusted_root_ca.pem").exists()
    assert (CERTS / "russian_trusted_sub_ca.pem").exists()


def test_certificates_match_official_fingerprints():
    assert _fingerprint(CERTS / "russian_trusted_root_ca.pem") == ROOT_CA_SHA256
    assert _fingerprint(CERTS / "russian_trusted_sub_ca.pem") == SUB_CA_SHA256


def test_context_contains_ministry_certificates():
    names = tls.ca_common_names()
    assert "Russian Trusted Root CA" in names
    assert "Russian Trusted Sub CA" in names


def test_embedded_root_ca_is_valid_and_matches():
    """Сертификат вшит в код — страховка, если каталог certs/ не попал в сборку."""
    from utils import root_ca

    der = ssl.PEM_cert_to_DER_cert(root_ca.ROOT_CA_PEM)
    assert hashlib.sha256(der).hexdigest().upper() == ROOT_CA_SHA256
    assert root_ca.ROOT_CA_SHA256 == ROOT_CA_SHA256


def test_context_works_without_certs_directory(monkeypatch):
    monkeypatch.delenv("EXTRA_CA_BUNDLE", raising=False)
    monkeypatch.setattr(tls, "DEFAULT_CA_DIR", Path("C:/нет-такого-каталога"))
    names = tls.ca_common_names(tls.build_ssl_context())
    assert "Russian Trusted Root CA" in names


def test_tls_probe_reports_failure_for_unreachable_host():
    ok, detail = tls.check_max_api_tls(host="localhost", timeout=2.0)
    assert ok is False
    assert detail


# ==================== Поиск файлов сертификатов ====================

def test_default_dir_is_used(monkeypatch):
    monkeypatch.delenv("EXTRA_CA_BUNDLE", raising=False)
    files = tls.ca_files()
    assert {f.name for f in files} == {
        "russian_trusted_root_ca.pem", "russian_trusted_sub_ca.pem"
    }


def test_env_can_point_to_single_file(monkeypatch):
    root_ca = CERTS / "russian_trusted_root_ca.pem"
    monkeypatch.setenv("EXTRA_CA_BUNDLE", str(root_ca))
    assert tls.ca_files() == [root_ca]


def test_env_can_point_to_directory(monkeypatch):
    monkeypatch.setenv("EXTRA_CA_BUNDLE", str(CERTS))
    names = {f.name for f in tls.ca_files()}
    assert "russian_trusted_root_ca.pem" in names


def test_missing_env_path_is_ignored(monkeypatch):
    monkeypatch.setenv("EXTRA_CA_BUNDLE", str(CERTS / "нет-такого-файла.pem"))
    assert tls.ca_files() == []
    # контекст всё равно строится — на системных доверенных центрах
    assert isinstance(tls.build_ssl_context(), ssl.SSLContext)


def test_build_context_keeps_system_cas(monkeypatch):
    monkeypatch.delenv("EXTRA_CA_BUNDLE", raising=False)
    names = tls.ca_common_names()
    # системные центры никуда не делись: их заметно больше двух
    assert len(names) > 2


# ==================== Клиент MAX использует наш контекст ====================

def test_max_api_session_uses_custom_context(monkeypatch):
    calls = []

    def fake_context():
        calls.append(True)
        return ssl.create_default_context()

    monkeypatch.setattr(max_api, "build_ssl_context", fake_context)
    api = max_api.MaxAPI("test-token")

    async def go():
        session = await api._get_session()
        await session.close()

    _run(go())
    assert calls, "клиент MAX должен строить контекст с сертификатами Минцифры"
