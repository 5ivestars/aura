"""Test del server MCP: strumenti di lettura, comando sulla luce, flussi ed errori."""

import re

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from aura.commands import MIN_CONFIRMATION_SECONDS, LightCommands
from aura.fake_gateway import FakeGateway
from aura.server import build_server

pytestmark = pytest.mark.anyio

READ_ONLY_TOOLS = {
    "check_access",
    "list_installations",
    "list_functions",
    "list_lights",
    "get_light_state",
}


async def test_exposes_read_tools_and_light_commands(server):
    async with Client(server) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
    assert set(tools) == READ_ONLY_TOOLS | {"set_light_state", "set_lights_state"}
    for name, tool in tools.items():
        assert tool.description
        assert tool.annotations.read_only_hint is (name in READ_ONLY_TOOLS)
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True
    on = tools["set_light_state"].input_schema["properties"]["on"]
    assert on["type"] == "boolean"
    assert "accendere" in on["description"]
    many = tools["set_lights_state"].input_schema
    assert many["properties"]["light_ids"]["type"] == "array"
    assert many["properties"]["confirmation_code"]["default"] == ""
    assert set(many["required"]) == {"installation_id", "light_ids", "on"}


async def test_instructions_reach_the_client(server):
    async with Client(server) as client:
        instructions = client.instructions
    assert "list_installations" in instructions
    assert "set_light_state" in instructions
    assert "set_lights_state" in instructions
    assert "confirmation_code" in instructions
    assert "non dedurli" in instructions
    # Comandi su più luci (D88) e richieste implicite (D89): prima la scelta dell'utente.
    assert "chiedi conferma esplicita" in instructions
    assert "senza chiedere di nuovo la conferma" in instructions
    assert "proponi una sola azione" in instructions


async def test_check_access(server):
    async with Client(server) as client:
        result = await client.call_tool("check_access")
    assert result.structured_content["connected"] is True


async def test_full_flow_to_light_state(server):
    async with Client(server) as client:
        installations = (await client.call_tool("list_installations")).structured_content
        installation_id = installations["result"][0]["id"]
        lights = (
            await client.call_tool("list_lights", {"installation_id": installation_id})
        ).structured_content["result"]
        bathroom = next(light for light in lights if light["room"] == "Bagno")
        state = (
            await client.call_tool(
                "get_light_state", {"installation_id": installation_id, "light_id": bathroom["id"]}
            )
        ).structured_content
    assert state == {"id": "luce-2", "name": "Luce bagno", "room": "Bagno", "is_on": False}


async def test_list_functions(server):
    async with Client(server) as client:
        result = await client.call_tool("list_functions", {"installation_id": "kit-demo"})
    functions = result.structured_content["result"]
    door = next(item for item in functions if item["id"] == "porta")
    assert door == {
        "id": "porta",
        "name": "Porta d'ingresso",
        "room": "Ingresso",
        "is_light": False,
        "types": ["knx:switching"],
        "is_group": False,
    }


async def test_turns_a_light_on_from_the_ai_service(server):
    async with Client(server) as client:
        command = (
            await client.call_tool(
                "set_light_state", {"installation_id": "kit-demo", "light_id": "luce-3", "on": True}
            )
        ).structured_content
        state = (
            await client.call_tool(
                "get_light_state", {"installation_id": "kit-demo", "light_id": "luce-3"}
            )
        ).structured_content
    assert command["requested_on"] is True
    assert command["name"] == "Luce camera"
    assert "Comando accettato" in command["detail"]
    assert state["is_on"] is True


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_many_lights_need_the_user_confirmation(gateway):
    clock = _Clock()
    server = build_server(gateway, commands=LightCommands(gateway, clock=clock))
    arguments = {"installation_id": "kit-demo", "light_ids": ["luce-1", "luce-2"], "on": False}
    async with Client(server) as client:
        with pytest.raises(ToolError, match="serve la conferma esplicita") as error:
            await client.call_tool("set_lights_state", arguments)
        assert "Luce soggiorno (Soggiorno); Luce bagno (Bagno)" in str(error.value)
        assert (await gateway.get_light_state("kit-demo", "luce-1")).is_on is True
        code = re.search(r'confirmation_code="(\d+)"', str(error.value)).group(1)
        clock.now += MIN_CONFIRMATION_SECONDS
        result = await client.call_tool(
            "set_lights_state", {**arguments, "confirmation_code": code}
        )
    commands = result.structured_content["result"]
    assert [command["id"] for command in commands] == ["luce-1", "luce-2"]
    assert (await gateway.get_light_state("kit-demo", "luce-1")).is_on is False


async def test_call_without_code_after_the_answer_does_not_ask_again(gateway):
    clock = _Clock()
    server = build_server(gateway, commands=LightCommands(gateway, clock=clock))
    arguments = {"installation_id": "kit-demo", "light_ids": ["luce-1", "luce-2"], "on": False}
    async with Client(server) as client:
        with pytest.raises(ToolError) as first:
            await client.call_tool("set_lights_state", arguments)
        clock.now += MIN_CONFIRMATION_SECONDS + 10
        with pytest.raises(ToolError, match="la conferma è già stata chiesta") as second:
            await client.call_tool("set_lights_state", arguments)
        code = re.search(r'confirmation_code="(\d+)"', str(second.value)).group(1)
        assert f'confirmation_code="{code}"' in str(first.value)
        await client.call_tool("set_lights_state", {**arguments, "confirmation_code": code})
    assert (await gateway.get_light_state("kit-demo", "luce-1")).is_on is False


async def test_lights_one_after_another_need_confirmation(gateway, server):
    async with Client(server) as client:
        await client.call_tool(
            "set_light_state", {"installation_id": "kit-demo", "light_id": "luce-1", "on": False}
        )
        with pytest.raises(ToolError, match="hai appena comandato un'altra luce"):
            await client.call_tool(
                "set_light_state",
                {"installation_id": "kit-demo", "light_id": "luce-2", "on": True},
            )
    assert (await gateway.get_light_state("kit-demo", "luce-2")).is_on is False


async def test_a_new_request_after_the_window_is_accepted(gateway):
    clock = _Clock()
    server = build_server(gateway, commands=LightCommands(gateway, clock=clock))
    async with Client(server) as client:
        await client.call_tool(
            "set_light_state", {"installation_id": "kit-demo", "light_id": "luce-1", "on": False}
        )
        clock.now = 25.0
        await client.call_tool(
            "set_light_state", {"installation_id": "kit-demo", "light_id": "luce-2", "on": True}
        )
    assert (await gateway.get_light_state("kit-demo", "luce-2")).is_on is True


async def test_light_group_state_is_not_reported(server):
    async with Client(server) as client:
        with pytest.raises(ToolError, match="non ne legge lo stato") as error:
            await client.call_tool(
                "get_light_state", {"installation_id": "kit-demo", "light_id": "gruppo-luci"}
            )
    assert "Non dire all'utente se il gruppo è acceso o spento" in str(error.value)


async def test_light_group_cannot_be_commanded(server):
    async with Client(server) as client:
        with pytest.raises(ToolError, match="gruppo di funzioni"):
            await client.call_tool(
                "set_light_state",
                {"installation_id": "kit-demo", "light_id": "gruppo-luci", "on": False},
            )


async def test_domain_errors_become_tool_errors(server):
    async with Client(server) as client:
        with pytest.raises(ToolError, match="non esiste"):
            await client.call_tool(
                "get_light_state", {"installation_id": "kit-demo", "light_id": "luce-9"}
            )


async def test_access_denied_is_reported():
    server = build_server(FakeGateway.with_demo_data(connected=False))
    async with Client(server) as client:
        with pytest.raises(ToolError, match="Accesso"):
            await client.call_tool("list_installations")


class _UnfinishedGateway(FakeGateway):
    async def check_access(self):
        raise NotImplementedError


async def test_missing_implementation_is_reported():
    server = build_server(_UnfinishedGateway([]))
    async with Client(server) as client:
        with pytest.raises(ToolError, match="non ancora disponibile"):
            await client.call_tool("check_access")


async def test_full_flow_on_knx_service(knx_gateway):
    async with Client(build_server(knx_gateway)) as client:
        access = (await client.call_tool("check_access")).structured_content
        lights = (
            await client.call_tool("list_lights", {"installation_id": "inst-1"})
        ).structured_content["result"]
        state = (
            await client.call_tool(
                "get_light_state", {"installation_id": "inst-1", "light_id": lights[0]["id"]}
            )
        ).structured_content
    assert access["connected"] is True
    assert [light["room"] for light in lights] == ["Soggiorno", "Bagno", "Camera da letto"]
    assert state == {"id": "luce-1", "name": "Luce soggiorno", "room": "Soggiorno", "is_on": True}


async def test_command_flow_on_knx_service(knx_api, knx_gateway):
    arguments = {"installation_id": "inst-1", "light_id": "luce-1"}
    async with Client(build_server(knx_gateway)) as client:
        await client.call_tool("set_light_state", {**arguments, "on": False})
        state = (await client.call_tool("get_light_state", arguments)).structured_content
    assert knx_api.writes[0]["data"][0]["attributes"]["value"] == "off"
    assert state["is_on"] is False


async def test_all_lights_on_knx_service(knx_api, knx_gateway):
    clock = _Clock()
    commands = LightCommands(knx_gateway, clock=clock, new_code=lambda: "4321")
    async with Client(build_server(knx_gateway, commands=commands)) as client:
        lights = (
            await client.call_tool("list_lights", {"installation_id": "inst-1"})
        ).structured_content["result"]
        arguments = {
            "installation_id": "inst-1",
            "light_ids": [light["id"] for light in lights],
            "on": False,
        }
        with pytest.raises(ToolError, match='confirmation_code="4321"'):
            await client.call_tool("set_lights_state", arguments)
        assert knx_api.writes == []
        clock.now += MIN_CONFIRMATION_SECONDS
        await client.call_tool("set_lights_state", {**arguments, "confirmation_code": "4321"})
    written = [write["data"][0]["id"] for write in knx_api.writes]
    assert written == ["luce-1-dp0", "luce-2-dp0", "luce-3-dp0"]


async def test_knx_errors_reach_the_ai_without_details(knx_api, knx_gateway):
    knx_api.statuses["/functions"] = 500
    async with Client(build_server(knx_gateway)) as client:
        with pytest.raises(ToolError) as error:
            await client.call_tool("list_lights", {"installation_id": "inst-1"})
    assert "errore HTTP 500" in str(error.value)
    assert "dettaglio del server" not in str(error.value)
    assert "knx.example.test" not in str(error.value)


class _BrokenGateway(FakeGateway):
    async def list_installations(self):
        raise RuntimeError("dettaglio interno da non mostrare")


async def test_unexpected_errors_are_masked():
    server = build_server(_BrokenGateway([]))
    async with Client(server) as client:
        with pytest.raises(ToolError) as error:
            await client.call_tool("list_installations")
    assert "dettaglio interno" not in str(error.value)
