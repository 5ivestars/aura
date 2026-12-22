"""Test dell'adattatore KNX IoT sul finto servizio: impianti, funzioni, luci, stato, comandi."""

from dataclasses import replace

import httpx2
import pytest
from knx_api import BASE_URL, TOKEN, scaling_datapoint, switch_datapoint

from aura import knx_client
from aura.config import KnxSettings, Settings
from aura.domain import Installation, Light, LightCommand, LightState, command_detail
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


def vimar_like_light(api, function_id="luce-1", *, state="On", enum=True) -> None:
    """Luce con un punto dati di solo comando e uno di stato con i valori ammessi."""
    command = untyped_datapoint(None, readable=False, writable=True)
    status = untyped_datapoint(state)
    if enum:
        status["attributes"]["enum"] = ["Off", "On"]
    api.datapoints[function_id] = [{"id": "comando", **command}, {"id": "stato", **status}]


async def test_turns_a_light_on_and_off(knx_api, knx_gateway):
    command = await knx_gateway.set_light_state("inst-1", "luce-2", True)
    assert command == LightCommand(
        id="luce-2",
        name="Luce bagno",
        room="Bagno",
        requested_on=True,
        detail=command_detail(True),
    )
    assert knx_api.writes == [
        {"data": [{"id": "luce-2-dp0", "type": "datapoint", "attributes": {"value": "on"}}]}
    ]
    assert (await knx_gateway.get_light_state("inst-1", "luce-2")).is_on
    await knx_gateway.set_light_state("inst-1", "luce-2", False)
    assert knx_api.writes[-1]["data"][0]["attributes"]["value"] == "off"
    assert not (await knx_gateway.get_light_state("inst-1", "luce-2")).is_on


async def test_command_request_follows_the_specification(knx_api, knx_gateway):
    await knx_gateway.set_light_state("inst-1", "luce-1", False)
    request = knx_api.requests[-1]
    assert request.method == "PUT"
    assert str(request.url) == f"{BASE_URL}/datapoints/values"
    assert request.headers["Content-Type"] == "application/vnd.api+json"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(("on", "value"), [(True, "On"), (False, "Off")])
async def test_command_uses_the_values_of_the_status_datapoint(knx_api, knx_gateway, on, value):
    vimar_like_light(knx_api, state="Off" if on else "On")
    await knx_gateway.set_light_state("inst-1", "luce-1", on)
    assert knx_api.writes[-1]["data"] == [
        {"id": "comando", "type": "datapoint", "attributes": {"value": value}}
    ]
    assert (await knx_gateway.get_light_state("inst-1", "luce-1")).is_on is on


async def test_command_prefers_the_values_of_the_command_datapoint(knx_api, knx_gateway):
    vimar_like_light(knx_api, enum=False)
    knx_api.datapoints["luce-1"][0]["attributes"]["enum"] = ["0", "1"]
    await knx_gateway.set_light_state("inst-1", "luce-1", True)
    assert knx_api.writes[-1]["data"][0]["attributes"]["value"] == "1"


async def test_command_without_values_uses_on_off(knx_api, knx_gateway):
    vimar_like_light(knx_api, enum=False)
    await knx_gateway.set_light_state("inst-1", "luce-1", True)
    assert knx_api.writes[-1]["data"][0] == {
        "id": "comando",
        "type": "datapoint",
        "attributes": {"value": "on"},
    }


async def test_command_prefers_the_command_datapoint(knx_api, knx_gateway):
    knx_api.datapoints["luce-1"] = [
        {"id": "stato", **switch_datapoint("on", title="Stato")},
        {"id": "comando", **switch_datapoint("on", title="Accensione")},
        {"id": "livello", **scaling_datapoint("40")},
    ]
    await knx_gateway.set_light_state("inst-1", "luce-1", False)
    assert knx_api.writes[-1]["data"][0]["id"] == "comando"


async def test_command_on_datapoints_without_writable_flag(knx_api, knx_gateway):
    datapoint = switch_datapoint("off")
    del datapoint["attributes"]["writable"]
    knx_api.datapoints["luce-1"] = [{"id": "dp", **datapoint}]
    await knx_gateway.set_light_state("inst-1", "luce-1", True)
    assert knx_api.writes[-1]["data"][0]["id"] == "dp"


@pytest.mark.parametrize(
    "datapoints",
    [
        [],
        [{"id": "sola-lettura", **switch_datapoint("on", writable=False)}],
        [{"id": "livello", **scaling_datapoint("40")}],
        [{**switch_datapoint("on")}],
    ],
)
async def test_light_without_command_datapoint(knx_api, knx_gateway, datapoints):
    knx_api.datapoints["luce-1"] = datapoints
    with pytest.raises(GatewayError, match="punto dati di comando"):
        await knx_gateway.set_light_state("inst-1", "luce-1", True)
    assert knx_api.writes == []


@pytest.mark.parametrize("light_id", ["porta", "luce-9", " "])
async def test_command_on_something_that_is_not_a_light(knx_api, knx_gateway, light_id):
    with pytest.raises(NotFoundError, match="non esiste"):
        await knx_gateway.set_light_state("inst-1", light_id, True)
    assert knx_api.writes == []


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (403, AccessDeniedError, "scope 'write' in AURA_KNX_SCOPE e poi un nuovo login"),
        (400, GatewayError, "rifiutato il valore del comando"),
        (422, GatewayError, "rifiutato il valore del comando"),
        (404, NotFoundError, "Elemento non trovato"),
        (501, GatewayError, "non supportata"),
    ],
)
async def test_command_errors(knx_api, knx_gateway, status, error, message):
    knx_api.write_status = status
    with pytest.raises(error, match=message):
        await knx_gateway.set_light_state("inst-1", "luce-1", False)
    assert (await knx_gateway.get_light_state("inst-1", "luce-1")).is_on


async def test_accepted_command_is_a_success(knx_api, knx_gateway):
    knx_api.write_status = 202
    command = await knx_gateway.set_light_state("inst-1", "luce-1", False)
    assert command.requested_on is False


async def test_command_renews_an_expired_token(knx_api):
    settings = KnxSettings(
        base_url=BASE_URL, access_token="scaduto", client_id="aura", refresh_token="r-0"
    )
    client = KnxApiClient(settings, transport=knx_api.transport())
    await client.put_datapoint_values({"luce-1-dp0": "off"})
    puts = [r for r in knx_api.requests if r.method == "PUT"]
    assert [r.headers["Authorization"] for r in puts] == ["Bearer scaduto", "Bearer token-1"]
    assert len(knx_api.writes) == 1
    await client.aclose()


def add_light_group(api, types=("acme:lightGroup",)) -> None:
    api.add_function(
        "gruppo-luci",
        "Tutte le luci",
        list(types),
        room="Intero impianto",
        datapoints=[switch_datapoint("on")],
    )


async def test_light_group_is_not_a_light(knx_api, knx_gateway):
    add_light_group(knx_api)
    functions = {f.id: f for f in await knx_gateway.list_functions("inst-1")}
    assert functions["gruppo-luci"].is_group
    assert not functions["gruppo-luci"].is_light
    assert not functions["luce-1"].is_group
    assert "gruppo-luci" not in [light.id for light in await knx_gateway.list_lights("inst-1")]


@pytest.mark.parametrize("call", ["get", "set"])
async def test_light_group_is_refused_with_a_clear_message(knx_api, knx_gateway, call):
    add_light_group(knx_api)
    with pytest.raises(GatewayError, match="'Tutte le luci' è un gruppo di funzioni"):
        if call == "get":
            await knx_gateway.get_light_state("inst-1", "gruppo-luci")
        else:
            await knx_gateway.set_light_state("inst-1", "gruppo-luci", False)
    assert knx_api.writes == []


async def test_group_types_are_configurable(knx_api, make_knx_gateway, knx_settings):
    add_light_group(knx_api, types=("acme:SS_Light_Multi",))
    default = {f.id: f for f in await make_knx_gateway(knx_settings).list_functions("inst-1")}
    assert default["gruppo-luci"].is_light
    settings = replace(knx_settings, knx=replace(knx_settings.knx, group_types=("multi",)))
    lights = await make_knx_gateway(settings).list_lights("inst-1")
    assert [light.id for light in lights] == ["luce-1", "luce-2", "luce-3"]


def add_kit_light_group(api) -> None:
    """Come nel kit: stessi tipi e punti dati di una luce, ma nell'ambiente radice."""
    api.add_function(
        "luce-generale",
        "Luci di casa",
        ["knx:switchLight", "urn:knx:fct.switchLight"],
        room="Casa",
        datapoints=[switch_datapoint("on")],
        at_root=True,
    )


async def test_function_in_the_root_location_is_a_group(knx_api, knx_gateway):
    add_kit_light_group(knx_api)
    functions = {f.id: f for f in await knx_gateway.list_functions("inst-1")}
    assert functions["luce-generale"].is_group
    assert not functions["luce-generale"].is_light
    assert functions["luce-generale"].room == "Casa"
    assert [f.id for f in functions.values() if f.is_light] == ["luce-1", "luce-2", "luce-3"]
    lights = await knx_gateway.list_lights("inst-1")
    assert [light.id for light in lights] == ["luce-1", "luce-2", "luce-3"]


@pytest.mark.parametrize("call", ["get", "set"])
async def test_group_in_the_root_location_is_refused(knx_api, knx_gateway, call):
    add_kit_light_group(knx_api)
    with pytest.raises(GatewayError, match="'Luci di casa' è un gruppo di funzioni"):
        if call == "get":
            await knx_gateway.get_light_state("inst-1", "luce-generale")
        else:
            await knx_gateway.set_light_state("inst-1", "luce-generale", False)
    assert knx_api.writes == []


async def test_lights_in_rooms_are_still_commanded(knx_api, knx_gateway):
    add_kit_light_group(knx_api)
    await knx_gateway.set_light_state("inst-1", "luce-1", False)
    assert knx_api.writes[-1]["data"][0]["id"] == "luce-1-dp0"


async def test_root_is_asked_once_per_location(knx_api, knx_gateway):
    add_kit_light_group(knx_api)
    knx_api.add_function("presa", "Presa soggiorno", ["knx:switching"], room="Soggiorno")
    await knx_gateway.list_functions("inst-1")
    asked = [r.url.path for r in knx_api.requests if r.url.path.endswith("/parentlocation")]
    assert sorted(asked) == [
        f"/api/v1/locations/loc-{room}/parentlocation"
        for room in ("Bagno", "Camera da letto", "Casa", "Ingresso", "Soggiorno")
    ]


@pytest.mark.parametrize("status", [404, 501])
async def test_without_parent_location_nothing_is_deduced(knx_api, knx_gateway, status):
    add_kit_light_group(knx_api)
    knx_api.statuses["/locations/loc-Casa/parentlocation"] = status
    lights = await knx_gateway.list_lights("inst-1")
    assert "luce-generale" in [light.id for light in lights]
    assert (await knx_gateway.get_light_state("inst-1", "luce-generale")).is_on
