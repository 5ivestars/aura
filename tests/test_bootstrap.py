"""Test dell'avvio: scelta dell'impianto con AURA_BACKEND, log e configurazione non valida."""

import logging

import pytest

import aura.__main__ as entrypoint
from aura.bootstrap import create_gateway
from aura.config import KnxSettings, Settings
from aura.fake_gateway import FakeGateway
from aura.knx_gateway import KnxIotGateway


def test_fake_backend_by_default():
    assert isinstance(create_gateway(Settings()), FakeGateway)


def test_knx_backend():
    knx = KnxSettings(base_url="https://knx.example.test", access_token="token")
    assert isinstance(create_gateway(Settings(backend="knx", knx=knx)), KnxIotGateway)


def test_main_starts_http_server(monkeypatch):
    calls = {}

    class _Server:
        def run(self, **kwargs):
            calls.update(kwargs)

    monkeypatch.setenv("AURA_PORT", "8100")
    monkeypatch.setattr(entrypoint, "build_server", lambda gateway: _Server())
    entrypoint.main()
    assert calls == {"transport": "http", "host": "127.0.0.1", "port": 8100, "show_banner": False}
    assert logging.getLogger("httpx2").level == logging.WARNING


def test_main_keeps_http_logs_in_debug(monkeypatch):
    monkeypatch.setenv("AURA_LOG_LEVEL", "DEBUG")
    monkeypatch.setattr(entrypoint, "build_server", lambda gateway: _NoopServer())
    logging.getLogger("httpx2").setLevel(logging.NOTSET)
    entrypoint.main()
    assert logging.getLogger("httpx2").level == logging.NOTSET


class _NoopServer:
    def run(self, **kwargs):
        pass


def test_main_stops_on_invalid_configuration(monkeypatch):
    monkeypatch.setenv("AURA_BACKEND", "knx")
    monkeypatch.delenv("AURA_KNX_BASE_URL", raising=False)
    with pytest.raises(SystemExit, match="Configurazione non valida: .*AURA_KNX_BASE_URL"):
        entrypoint.main()


def test_main_logs_the_knx_access_mode(monkeypatch, caplog):
    monkeypatch.setenv("AURA_BACKEND", "knx")
    monkeypatch.setenv("AURA_KNX_BASE_URL", "https://knx.example.test/api/v1")
    monkeypatch.setenv("AURA_KNX_CLIENT_ID", "aura")
    monkeypatch.setenv("AURA_KNX_CLIENT_SECRET", "segreto")
    monkeypatch.setenv("AURA_KNX_REFRESH_TOKEN", "rinnovo")
    monkeypatch.setattr(entrypoint, "build_server", lambda gateway: _NoopServer())
    with caplog.at_level(logging.INFO):
        entrypoint.main()
    assert "Accesso alle KNX IoT 3rd Party API: refresh token dell'utente" in caplog.text
    assert "segreto" not in caplog.text
    assert "rinnovo" not in caplog.text
    logging.getLogger("httpx2").setLevel(logging.NOTSET)
