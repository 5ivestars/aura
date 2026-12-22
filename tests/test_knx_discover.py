"""Test della diagnosi dell'URL base da /.well-known/knx (aura-knx-discover)."""

import httpx2
import pytest
from knx_api import BASE_URL, TOKEN, FakeKnxApi

from aura import knx_discover
from aura.config import KnxSettings, Settings
from aura.knx_client import KnxApiClient
from aura.knx_discover import expand, mask, run_discover

HOST = "https://knx.example.test"
PLANT = "7de4cf57-69dc-4dc7-90d7-164f5fc7e7fa"
PLANT_BASE = f"/api/v2/plants/{PLANT}"


def settings(base_url: str = f"{HOST}/api/v2", **changes) -> Settings:
    knx = KnxSettings(**{"base_url": base_url, "access_token": TOKEN, **changes})
    return Settings(backend="knx", knx=knx)


def discover(api: FakeKnxApi, config: Settings, transport=None) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = run_discover(config, write=lines.append, transport=transport or api.transport())
    return code, lines


def plant_api() -> FakeKnxApi:
    api = FakeKnxApi.with_kit()
    api.base_path = PLANT_BASE
    api.well_known = {
        "api": {"version": "2.1.0", "base": PLANT_BASE},
        "supportedversions": [{"version": "1.1.0", "base": "/api/v1"}],
        "links": [{"href": "/installations"}, {"href": "/node", "rel": "node"}, "rotto"],
    }
    return api


@pytest.mark.parametrize(
    ("path", "masked"),
    [
        (PLANT_BASE, "/api/v2/plants/<id>"),
        ("/api/v2/impianto123456/node", "/api/v2/<id>/node"),
        ("/api/v2/plants/{siteId}", "/api/v2/plants/{siteId}"),
        ("/api/v1", "/api/v1"),
        ("", ""),
    ],
)
def test_mask(path, masked):
    assert mask(path) == masked


@pytest.mark.parametrize(
    ("templates", "expanded"),
    [
        ({"siteId": {"values": ["casa 1", "casa 2"]}}, "/api/v2/plants/casa%201"),
        ({"siteId": {"values": []}}, None),
        ({"siteId": {"values": [3]}}, None),
        ({}, None),
        (None, None),
    ],
)
def test_expand(templates, expanded):
    assert expand("/api/v2/plants/{siteId}", templates) == expanded
    assert expand("/api/v2", templates) == "/api/v2"


def test_finds_the_base_with_the_users_plant():
    code, lines = discover(plant_api(), settings())
    text = "\n".join(lines)
    assert code == 0
    assert "  versione delle API: 2.1.0" in lines
    assert "  versione supportata: 1.1.0 (/api/v1)" in lines
    assert "  collegamento: /node (rel node)" in lines
    assert "  base: /api/v2/plants/<id>" in lines
    assert "Base configurata (AURA_KNX_BASE_URL): /api/v2" in lines
    assert "  /installations: HTTP 404" in lines
    assert "Base indicata dal servizio: /api/v2/plants/<id>" in lines
    assert "  /installations: HTTP 200, 1 elemento" in lines
    assert "  /functions: HTTP 200, 5 elementi" in lines
    assert "NON incollarla in chat" in text
    assert lines[-1] == f"AURA_KNX_BASE_URL={HOST}{PLANT_BASE}"
    # L'id dell'impianto compare solo nella riga da copiare in config.env.
    assert [line for line in lines if PLANT in line] == [lines[-1]]
    assert TOKEN not in text


def test_configured_base_that_already_works():
    api = FakeKnxApi.with_kit()
    code, lines = discover(api, settings(BASE_URL))
    assert code == 0
    assert "  Elemento non trovato sul servizio KNX IoT." in lines
    assert lines[-1] == "Esito: la base configurata permette di leggere gli impianti."


def test_base_with_variables():
    api = plant_api()
    api.well_known["api"] = {
        "version": "2.1.0",
        "base": "/api/v2/plants/{siteId}",
        "templates": {"siteId": {"values": [PLANT], "rel": "node"}},
    }
    code, lines = discover(api, settings())
    assert code == 0
    assert "  variabile {siteId}: 1 valori" in lines
    assert "  base con il primo valore di ogni variabile: /api/v2/plants/<id>" in lines
    assert lines[-1] == f"AURA_KNX_BASE_URL={HOST}{PLANT_BASE}"


@pytest.mark.parametrize("base", ["api/v2/{plantId}", "/api/v2/{plantId}/", "api/v2/{plantId}/"])
def test_base_without_leading_slash(base):
    api = plant_api()
    api.base_path = f"/api/v2/{PLANT}"
    api.well_known = {
        "api": {"version": "2.1.0", "base": base, "templates": {"plantId": {"values": [PLANT]}}}
    }
    code, lines = discover(api, settings())
    assert code == 0
    assert "  base con il primo valore di ogni variabile: /api/v2/<id>" in lines
    assert "Base indicata dal servizio: /api/v2/<id>" in lines
    assert "  /installations: HTTP 200, 1 elemento" in lines
    assert lines[-1] == f"AURA_KNX_BASE_URL={HOST}/api/v2/{PLANT}"
    assert ("  (la base non comincia con /: AURA la aggiunge)" in lines) is not base.startswith("/")


def test_base_with_variables_without_values():
    api = plant_api()
    api.well_known["api"] = {
        "base": "/api/v2/{siteId}/x/{locationId}",
        "templates": {"siteId": {"values": ["a"]}, "locationId": {"values": []}},
    }
    code, lines = discover(api, settings())
    assert code == 1
    assert "  versione delle API: non indicata" in lines
    assert "  variabile {locationId}: 0 valori" in lines
    assert "  la base ha variabili senza valori: AURA non la può completare da sola" in lines
    assert lines[-1].startswith("Esito: nessuna base permette di leggere impianti")


def test_document_without_base():
    api = plant_api()
    api.well_known = {"api": "rotto"}
    code, lines = discover(api, settings())
    assert code == 1
    assert "  base: non indicata" in lines


def test_resources_that_cannot_be_reached_are_reported():
    api = plant_api()

    def handler(request):
        if request.url.path.endswith("/devices"):
            raise httpx2.ConnectError("rete non disponibile", request=request)
        return api.handle(request)

    code, lines = discover(api, settings(), httpx2.MockTransport(handler))
    assert code == 0
    assert "  /devices: Impossibile raggiungere il servizio KNX IoT." in lines


def test_stops_without_a_session(tmp_path):
    config = settings(
        access_token="",
        client_id="aura",
        authorize_url="https://auth.example.test/auth",
        token_url="https://auth.example.test/token",
        redirect_uri="http://localhost:5000/redirect",
        token_file=str(tmp_path / "token.json"),
    )
    code, lines = discover(plant_api(), config)
    assert code == 1
    assert lines[-1].startswith("Diagnosi non riuscita: Serve il login dell'utente")


@pytest.mark.anyio
async def test_probe_counts_without_returning_data():
    api = FakeKnxApi.with_kit()
    api.raw_bodies["/lista"] = b'{"data": [{}, {}]}'
    api.raw_bodies["/html"] = b"<html></html>"
    api.raw_bodies["/vettore"] = b"[1, 2]"
    api.raw_bodies["/vuoto"] = b'{"meta": {}}'
    settings_ = KnxSettings(
        base_url=BASE_URL,
        access_token="scaduto",
        client_id="aura",
        client_secret="segreto",
        refresh_token="rinnovo-0",
    )
    client = KnxApiClient(settings_, transport=api.transport())
    try:
        assert await client.probe(f"{BASE_URL}/functions/luce-1") == (200, 1)
        assert await client.probe(f"{BASE_URL}/lista") == (200, 2)
        assert await client.probe(f"{BASE_URL}/html") == (200, None)
        assert await client.probe(f"{BASE_URL}/vettore") == (200, None)
        assert await client.probe(f"{BASE_URL}/vuoto") == (200, None)
        assert await client.probe(f"{BASE_URL}/manca") == (404, None)
    finally:
        await client.aclose()
    assert len(api.token_requests) == 1


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_command(monkeypatch):
    monkeypatch.setenv("AURA_BACKEND", "knx")
    monkeypatch.setenv("AURA_KNX_BASE_URL", BASE_URL)
    monkeypatch.setenv("AURA_KNX_ACCESS_TOKEN", TOKEN)
    seen = []
    monkeypatch.setattr(knx_discover, "run_discover", lambda settings: seen.append(settings) or 1)
    with pytest.raises(SystemExit) as exit_info:
        knx_discover.discover_main([])
    assert exit_info.value.code == 1
    assert seen[0].knx.base_url == BASE_URL
    monkeypatch.setenv("AURA_BACKEND", "fake")
    with pytest.raises(SystemExit, match="solo con AURA_BACKEND=knx"):
        knx_discover.discover_main([])
