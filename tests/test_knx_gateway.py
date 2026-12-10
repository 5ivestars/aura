"""Test dell'adattatore KNX IoT sul finto servizio: impianti, funzioni, luci, stato, errori."""

from dataclasses import replace

import httpx2
import pytest
from knx_api import BASE_URL, TOKEN, scaling_datapoint, switch_datapoint

from aura import knx_client
from aura.config import KnxSettings, Settings
from aura.domain import Installation, Light, LightState
from aura.errors import AccessDeniedError, GatewayError, NotFoundError
from aura.knx_client import KnxApiClient
from aura.knx_gateway import NO_ROOM, KnxIotGateway

pytestmark = pytest.mark.anyio


async def test_lists_installations(knx_gateway):
    assert await knx_gateway.list_installations() == [
        Installation(id="inst-1", name="Casa di prova")
    ]


@pytest.mark.parametrize("status", [None, 404, 501])
async def test_falls_back_to_sites(knx_api, knx_gateway, status):
    if status is None:
        knx_api.installations = []
    else:
        knx_api.statuses["/installations"] = status
    knx_api.sites = [{"id": "site-1", "type": "location", "attributes": {"title": "Kit bianco"}}]
    assert await knx_gateway.list_installations() == [Installation(id="site-1", name="Kit bianco")]


async def test_title_falls_back_to_id(knx_api, knx_gateway):
    knx_api.installations = [{"id": "inst-9", "type": "installation"}, {"type": "senza id"}]
    assert await knx_gateway.list_installations() == [Installation(id="inst-9", name="inst-9")]


async def test_check_access_ok(knx_gateway):
    status = await knx_gateway.check_access()
    assert status.connected
    assert "1 impianto disponibile" in status.detail


async def test_check_access_counts_installations(knx_api, knx_gateway):
    knx_api.installations.append({"id": "inst-2", "attributes": {"title": "Seconda casa"}})
    assert "2 impianti disponibili" in (await knx_gateway.check_access()).detail


async def test_check_access_with_invalid_token(knx_api, knx_gateway):
    knx_api.valid_tokens = {"altro"}
    status = await knx_gateway.check_access()
    assert not status.connected
    assert "Accesso negato" in status.detail


async def test_check_access_suggests_discovery_when_base_is_wrong(knx_api, knx_gateway):
    knx_api.base_path = "/api/v2/plants/altro"
    status = await knx_gateway.check_access()
    assert not status.connected
    assert status.detail == (
        "Elemento non trovato sul servizio KNX IoT. Controllare AURA_KNX_BASE_URL con il "
        "comando aura-knx-discover."
    )


async def test_lists_functions_with_rooms_and_types(knx_gateway):
    functions = {f.id: f for f in await knx_gateway.list_functions("inst-1")}
    assert set(functions) == {"porta", "luce-1", "luce-2", "luce-3", "termostato"}
    assert functions["luce-1"].room == "Soggiorno"
    assert functions["luce-1"].types == ("knx:switchLight", "urn:knx:fct.switchLight")
    assert functions["termostato"].room == NO_ROOM
    assert not functions["porta"].is_light


async def test_function_without_location_endpoint(knx_api, knx_gateway):
    knx_api.statuses["/functions/porta/location"] = 404
    functions = {f.id: f for f in await knx_gateway.list_functions("inst-1")}
    assert functions["porta"].room == NO_ROOM


async def test_lists_lights_by_type_and_trade(knx_gateway):
    assert await knx_gateway.list_lights("inst-1") == [
        Light(id="luce-1", name="Luce soggiorno", room="Soggiorno"),
        Light(id="luce-2", name="Luce bagno", room="Bagno"),
        Light(id="luce-3", name="Luce camera", room="Camera da letto"),
    ]


async def test_light_types_are_configurable(make_knx_gateway, knx_settings):
    settings = replace(knx_settings, knx=replace(knx_settings.knx, light_types=("switching",)))
    lights = await make_knx_gateway(settings).list_lights("inst-1")
    assert [light.id for light in lights] == ["porta"]


async def test_unknown_installation(knx_gateway):
    with pytest.raises(NotFoundError, match="L'impianto 'altro' non esiste"):
        await knx_gateway.list_lights("altro")


async def test_light_state_on_and_off(knx_gateway):
    assert await knx_gateway.get_light_state("inst-1", "luce-1") == LightState(
        id="luce-1", name="Luce soggiorno", room="Soggiorno", is_on=True
    )
    assert not (await knx_gateway.get_light_state("inst-1", "luce-2")).is_on
    assert not (await knx_gateway.get_light_state("inst-1", "luce-3")).is_on


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        (1, True),
        (0, False),
        ("ON", True),
        ("spento", False),
        ("1", True),
        ("0.0", False),
        (["on"], True),
    ],
)
async def test_light_state_values(knx_api, knx_gateway, value, expected):
    knx_api.datapoints["luce-1"] = [{"id": "dp", **switch_datapoint(value)}]
    assert (await knx_gateway.get_light_state("inst-1", "luce-1")).is_on is expected


async def test_prefers_status_datapoint(knx_api, knx_gateway):
    knx_api.datapoints["luce-1"] = [
        {"id": "comando", **switch_datapoint("off", title="Comando")},
        {"id": "stato", **switch_datapoint("on", writable=False, title="Stato")},
    ]
    assert (await knx_gateway.get_light_state("inst-1", "luce-1")).is_on


async def test_skips_unreadable_datapoints(knx_api, knx_gateway):
    unreadable = switch_datapoint("on")
    unreadable["attributes"]["readable"] = False
    knx_api.datapoints["luce-1"] = [
        {"id": "a", **unreadable},
        {"id": "b", **scaling_datapoint("0")},
    ]
    assert not (await knx_gateway.get_light_state("inst-1", "luce-1")).is_on


@pytest.mark.parametrize(("value", "expected"), [("63", True), ("0", False)])
async def test_brightness_when_switch_is_missing(knx_api, knx_gateway, value, expected):
    knx_api.datapoints["luce-2"] = [{"id": "dp", **scaling_datapoint(value)}]
    assert (await knx_gateway.get_light_state("inst-1", "luce-2")).is_on is expected


@pytest.mark.parametrize(
    ("datapoints", "message"),
    [
        ([], "manca il punto dati"),
        ([switch_datapoint(None)], "non è ancora disponibile"),
        ([switch_datapoint([])], "non è ancora disponibile"),
        ([switch_datapoint("forse")], "non riconosciuto"),
    ],
)
async def test_unreadable_light_state(knx_api, knx_gateway, datapoints, message):
    knx_api.datapoints["luce-1"] = [{"id": f"dp{i}", **dp} for i, dp in enumerate(datapoints)]
    with pytest.raises(GatewayError, match=message):
        await knx_gateway.get_light_state("inst-1", "luce-1")


@pytest.mark.parametrize("light_id", ["porta", "luce-9", "../installations"])
async def test_light_not_found(knx_api, knx_gateway, light_id):
    with pytest.raises(NotFoundError, match=f"La luce '{light_id}' non esiste"):
        await knx_gateway.get_light_state("inst-1", light_id)


async def test_light_id_stays_one_path_segment(knx_api, knx_gateway):
    with pytest.raises(NotFoundError):
        await knx_gateway.get_light_state("inst-1", "../installations")
    paths = [r.url.raw_path.split(b"?")[0] for r in knx_api.requests]
    assert b"/api/v1/functions/..%2Finstallations" in paths


async def test_function_with_null_data(knx_api, knx_gateway):
    knx_api.raw_bodies["/functions/luce-1"] = b'{"data": null}'
    with pytest.raises(NotFoundError):
        await knx_gateway.get_light_state("inst-1", "luce-1")


async def test_reads_every_page(knx_api, knx_gateway, monkeypatch):
    monkeypatch.setattr(knx_client, "_PAGE_SIZE", 2)
    functions = await knx_gateway.list_functions("inst-1")
    assert len(functions) == 5
    pages = [r for r in knx_api.requests if r.url.path.endswith("/functions")]
    assert [r.url.params["page[number]"] for r in pages] == ["0", "1", "2"]


async def test_sends_json_api_headers(knx_api, knx_gateway):
    await knx_gateway.list_installations()
    request = knx_api.requests[0]
    assert request.headers["Accept"] == "application/vnd.api+json"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert str(request.url).startswith(f"{BASE_URL}/installations")


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (401, AccessDeniedError, "token non valido"),
        (403, AccessDeniedError, "scope 'read'"),
        (405, GatewayError, "non supportata"),
        (429, GatewayError, "Troppe richieste"),
        (500, GatewayError, "errore HTTP 500"),
    ],
)
async def test_http_errors(knx_api, knx_gateway, status, error, message):
    knx_api.statuses["/functions"] = status
    with pytest.raises(error, match=message):
        await knx_gateway.list_functions("inst-1")


@pytest.mark.parametrize("body", [b"non json", b"[1, 2]", b'{"data": {"id": "x"}}'])
async def test_invalid_collections(knx_api, knx_gateway, body):
    knx_api.raw_bodies["/functions"] = body
    with pytest.raises(GatewayError, match="Risposta non valida"):
        await knx_gateway.list_functions("inst-1")


async def test_collection_without_total_is_read_once(knx_api, knx_gateway):
    knx_api.raw_bodies["/functions"] = b'{"data": [{"id": "x", "type": "function"}, 3]}'
    functions = await knx_gateway.list_functions("inst-1")
    assert [(f.id, f.name, f.room, f.is_light) for f in functions] == [("x", "x", NO_ROOM, False)]


async def test_invalid_single_item(knx_api, knx_gateway):
    knx_api.raw_bodies["/functions/luce-1"] = b'{"data": [1]}'
    with pytest.raises(GatewayError, match="Risposta non valida"):
        await knx_gateway.get_light_state("inst-1", "luce-1")


async def test_server_error_without_json_body(knx_api, knx_gateway):
    def broken(request):
        return httpx2.Response(502, content=b"<html>Bad gateway</html>")

    client = KnxApiClient(
        KnxSettings(base_url=BASE_URL, access_token=TOKEN), transport=httpx2.MockTransport(broken)
    )
    gateway = KnxIotGateway(Settings(backend="knx"), client=client)
    with pytest.raises(GatewayError, match="errore HTTP 502"):
        await gateway.list_installations()


@pytest.mark.parametrize(
    ("exception", "message"),
    [(httpx2.ConnectTimeout, "timeout"), (httpx2.ConnectError, "Impossibile raggiungere")],
)
async def test_network_errors(exception, message):
    def fail(request):
        raise exception("rete non disponibile", request=request)

    client = KnxApiClient(
        KnxSettings(base_url=BASE_URL, access_token=TOKEN), transport=httpx2.MockTransport(fail)
    )
    gateway = KnxIotGateway(Settings(backend="knx"), client=client)
    status = await gateway.check_access()
    assert not status.connected
    assert message in status.detail
    await client.aclose()


async def test_default_client_is_created_from_settings(knx_settings):
    gateway = KnxIotGateway(knx_settings)
    assert isinstance(gateway._client, KnxApiClient)
    await gateway._client.aclose()


async def test_stops_after_max_pages(knx_api, knx_gateway, monkeypatch):
    monkeypatch.setattr(knx_client, "_PAGE_SIZE", 2)
    monkeypatch.setattr(knx_client, "_MAX_PAGES", 1)
    assert len(await knx_gateway.list_functions("inst-1")) == 2


async def test_types_in_other_formats(knx_api, knx_gateway):
    knx_api.functions["porta"]["meta"] = {"@type": {"non": "una lista"}}
    knx_api.functions["termostato"]["meta"] = {"@type": "knx:switchLight"}
    functions = {f.id: f for f in await knx_gateway.list_functions("inst-1")}
    assert functions["porta"].types == ()
    assert functions["termostato"].types == ("knx:switchLight",)
    assert functions["termostato"].is_light


def untyped_datapoint(value, *, readable=True, writable=False, unit=None) -> dict:
    """Punto dati senza `datapointType`, come lo restituiscono alcuni servizi."""
    attributes = {
        "title": "Punto dati",
        "readable": readable,
        "writable": writable,
        "valueType": "string",
        "value": value,
    }
    if unit is not None:
        attributes["unit"] = unit
    return {"type": "datapoint", "attributes": attributes}


async def test_types_from_vendor_fields_in_meta(knx_api, knx_gateway):
    knx_api.functions["termostato"]["meta"] = {
        "acme:ssType": "SS_Light_Switch",
        "acme:sfType": "SF_Light",
        "typedescription": "https://schema.example.test/function",
    }
    knx_api.functions["porta"]["meta"] = {"acme:ssType": "SS_Access", "acme:sfType": "SF_Door"}
    functions = {f.id: f for f in await knx_gateway.list_functions("inst-1")}
    assert functions["termostato"].types == ("SS_Light_Switch", "SF_Light")
    assert functions["termostato"].is_light
    assert functions["porta"].types == ("SS_Access", "SF_Door")
    assert not functions["porta"].is_light


async def test_repeated_types_are_listed_once(knx_api, knx_gateway):
    knx_api.functions["porta"]["meta"] = {"@type": ["knx:switching"], "acme:Type": "knx:switching"}
    functions = {f.id: f for f in await knx_gateway.list_functions("inst-1")}
    assert functions["porta"].types == ("knx:switching",)


@pytest.mark.parametrize(
    ("value", "expected"), [("on", True), ("OFF", False), ("1", True), ("0", False)]
)
async def test_light_state_without_datapoint_types(knx_api, knx_gateway, value, expected):
    knx_api.datapoints["luce-1"] = [
        {"id": "comando", **untyped_datapoint(None, readable=False, writable=True)},
        {"id": "stato", **untyped_datapoint(value)},
    ]
    assert (await knx_gateway.get_light_state("inst-1", "luce-1")).is_on is expected


@pytest.mark.parametrize(("value", "expected"), [("40", True), ("0", False)])
async def test_brightness_with_percent_sign(knx_api, knx_gateway, value, expected):
    knx_api.datapoints["luce-2"] = [
        {"id": "comando", **untyped_datapoint(None, readable=False, writable=True)},
        {"id": "livello", **untyped_datapoint(value, unit="%")},
    ]
    assert (await knx_gateway.get_light_state("inst-1", "luce-2")).is_on is expected


async def test_untyped_datapoints_without_readable_state(knx_api, knx_gateway):
    knx_api.datapoints["luce-1"] = [
        {"id": "comando", **untyped_datapoint(None, readable=False, writable=True)}
    ]
    with pytest.raises(GatewayError, match="manca il punto dati"):
        await knx_gateway.get_light_state("inst-1", "luce-1")


@pytest.mark.parametrize("light_id", ["", "  "])
async def test_empty_light_id(knx_api, knx_gateway, light_id):
    with pytest.raises(NotFoundError, match="non esiste"):
        await knx_gateway.get_light_state("inst-1", light_id)
    assert not any(b"/functions/" in r.url.raw_path for r in knx_api.requests)
