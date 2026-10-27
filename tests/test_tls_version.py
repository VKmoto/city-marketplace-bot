"""Версия TLS для наших исходящих соединений.

Живой контекст: на маршрутах через ТСПУ TLS 1.3 иногда обрывается непредсказуемо,
и запросы до MAX API / платёжного провайдера падают на handshake. Входящий TLS
терминирует хостинг, поэтому версию для входящих задаёт только он; а вот свои
исходящие соединения мы можем прижать к 1.2 сами — настройкой `TLS_MAX_VERSION`.
"""
import ssl

from utils import tls


def test_default_is_tls12():
    ctx = tls.build_ssl_context()

    assert ctx.maximum_version == ssl.TLSVersion.TLSv1_2


def test_can_allow_tls13(monkeypatch):
    monkeypatch.setattr(tls, "TLS_MAX_VERSION", "1.3")

    assert tls.max_version_from_env() == ssl.TLSVersion.TLSv1_3


def test_off_means_library_default(monkeypatch):
    monkeypatch.setattr(tls, "TLS_MAX_VERSION", "default")

    assert tls.max_version_from_env() is None


def test_unknown_value_falls_back_to_tls12(monkeypatch):
    monkeypatch.setattr(tls, "TLS_MAX_VERSION", "tls9")

    assert tls.max_version_from_env() == ssl.TLSVersion.TLSv1_2


def test_minimum_is_lowered_when_limit_is_lower(monkeypatch):
    """Если библиотека подняла минимум выше предела, контекст должен остаться рабочим."""
    monkeypatch.setattr(tls, "TLS_MAX_VERSION", "1.2")
    base = ssl.create_default_context()
    base.minimum_version = ssl.TLSVersion.TLSv1_3

    ctx = tls.build_ssl_context(base)

    assert ctx.maximum_version == ssl.TLSVersion.TLSv1_2
    assert ctx.minimum_version <= ctx.maximum_version
