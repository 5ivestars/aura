"""Test dell'impianto simulato in memoria."""

import pytest

from aura.domain import Installation, Light, LightCommand, LightState, command_detail
from aura.errors import AccessDeniedError, GatewayError, NotFoundError
from aura.fake_gateway import FakeGateway

pytestmark = pytest.mark.anyio


async def test_access_ok(gateway):
    status = await gateway.check_access()
    assert status.connected


async def test_lists_demo_installation(gateway):
    assert await gateway.list_installations() == [
        Installation(id="kit-demo", name="Kit View Wireless (simulato)")
    ]


async def test_functions_follow_the_kit_layout(gateway):
    functions = await gateway.list_functions("kit-demo")
    rooms = {function.room for function in functions}
    assert rooms == {"Ingresso", "Soggiorno", "Bagno", "Camera da letto", "Intero impianto"}
    assert sum(function.is_light for function in functions) == 3
    groups = [function for function in functions if function.is_group]
    assert [(group.id, group.is_light) for group in groups] == [("gruppo-luci", False)]


async def test_lists_lights_with_rooms(gateway):
    lights = await gateway.list_lights("kit-demo")
    assert [light.room for light in lights] == ["Soggiorno", "Bagno", "Camera da letto"]
    assert lights[0] == Light(id="luce-1", name="Luce soggiorno", room="Soggiorno")


async def test_light_state(gateway):
    state = await gateway.get_light_state("kit-demo", "luce-1")
    assert state == LightState(id="luce-1", name="Luce soggiorno", room="Soggiorno", is_on=True)
    assert not (await gateway.get_light_state("kit-demo", "luce-2")).is_on


async def test_unknown_installation(gateway):
    with pytest.raises(NotFoundError, match="non esiste"):
        await gateway.list_lights("altro")


@pytest.mark.parametrize("light_id", ["luce-9", "porta"])
async def test_unknown_light(gateway, light_id):
    with pytest.raises(NotFoundError, match=light_id):
        await gateway.get_light_state("kit-demo", light_id)
    with pytest.raises(NotFoundError, match=light_id):
        await gateway.set_light_state("kit-demo", light_id, True)


async def test_turns_a_light_on_and_off(gateway):
    command = await gateway.set_light_state("kit-demo", "luce-2", True)
    assert command == LightCommand(
        id="luce-2", name="Luce bagno", room="Bagno", requested_on=True, detail=command_detail(True)
    )
    assert (await gateway.get_light_state("kit-demo", "luce-2")).is_on
    await gateway.set_light_state("kit-demo", "luce-2", False)
    assert not (await gateway.get_light_state("kit-demo", "luce-2")).is_on


async def test_light_group_is_not_a_light(gateway):
    assert "gruppo-luci" not in [light.id for light in await gateway.list_lights("kit-demo")]
    with pytest.raises(GatewayError, match="è un gruppo di funzioni"):
        await gateway.set_light_state("kit-demo", "gruppo-luci", False)
    with pytest.raises(GatewayError, match="è un gruppo di funzioni"):
        await gateway.get_light_state("kit-demo", "gruppo-luci")


def test_command_detail_says_how_to_check():
    assert "accesa" in command_detail(True)
    assert "spenta" in command_detail(False)
    assert "get_light_state" in command_detail(True)


async def test_without_access():
    gateway = FakeGateway.with_demo_data(connected=False)
    assert not (await gateway.check_access()).connected
    with pytest.raises(AccessDeniedError):
        await gateway.list_installations()
    with pytest.raises(AccessDeniedError):
        await gateway.list_lights("kit-demo")
    with pytest.raises(AccessDeniedError):
        await gateway.set_light_state("kit-demo", "luce-1", False)
