"""Test dei comandi sulle luci: conferma per più luci (D88) e comandi in sequenza."""

import asyncio
import re

import pytest

from aura.commands import (
    CODE_TTL_SECONDS,
    CONFIRMATION_WINDOW_SECONDS,
    MIN_CONFIRMATION_SECONDS,
    ConfirmationRequiredError,
    LightCommands,
)
from aura.errors import GatewayError, NotFoundError
from aura.fake_gateway import FakeGateway

pytestmark = pytest.mark.anyio

ALL = ["luce-1", "luce-2", "luce-3"]


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Codes:
    def __init__(self) -> None:
        self.issued = 0

    def __call__(self) -> str:
        self.issued += 1
        return str(1000 + self.issued)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def codes():
    return Codes()


@pytest.fixture
def commands(gateway, clock, codes):
    return LightCommands(gateway, clock=clock, new_code=codes)


async def is_on(gateway, light_id):
    return (await gateway.get_light_state("kit-demo", light_id)).is_on


async def ask(commands, ids=ALL, on=False, code=""):
    """Prima chiamata (o conferma sbagliata): restituisce il codice del rifiuto."""
    with pytest.raises(ConfirmationRequiredError) as error:
        await commands.set_many("kit-demo", ids, on, code)
    return re.search(r'confirmation_code="(\d+)"', str(error.value)).group(1), str(error.value)


async def test_one_light_needs_no_confirmation(gateway, commands):
    command = await commands.set_one("kit-demo", "luce-2", True)
    assert command.requested_on is True
    assert await is_on(gateway, "luce-2")


async def test_same_light_again_is_accepted(gateway, commands):
    await commands.set_one("kit-demo", "luce-2", True)
    await commands.set_one("kit-demo", "luce-2", False)
    assert not await is_on(gateway, "luce-2")


async def test_other_light_soon_after_is_refused(gateway, commands, clock):
    await commands.set_one("kit-demo", "luce-1", False)
    clock.now += CONFIRMATION_WINDOW_SECONDS - 1
    with pytest.raises(ConfirmationRequiredError, match="Usa set_lights_state"):
        await commands.set_one("kit-demo", "luce-2", True)
    assert not await is_on(gateway, "luce-2")


async def test_other_light_after_the_window_is_accepted(gateway, commands, clock):
    await commands.set_one("kit-demo", "luce-1", False)
    clock.now += CONFIRMATION_WINDOW_SECONDS
    await commands.set_one("kit-demo", "luce-2", True)
    assert await is_on(gateway, "luce-2")


async def test_other_installation_is_independent(commands):
    await commands.set_one("kit-demo", "luce-1", False)
    assert commands._follows_other_light("altro-impianto", "luce-2") is False
    assert commands._follows_other_light("kit-demo", "luce-2") is True


async def test_parallel_commands_on_two_lights(gateway, commands):
    results = await asyncio.gather(
        commands.set_one("kit-demo", "luce-2", True),
        commands.set_one("kit-demo", "luce-3", True),
        return_exceptions=True,
    )
    assert sum(isinstance(result, ConfirmationRequiredError) for result in results) == 1
    assert [await is_on(gateway, light) for light in ("luce-2", "luce-3")].count(True) == 1


async def test_failed_command_does_not_count(gateway, commands):
    with pytest.raises(GatewayError, match="gruppo di funzioni"):
        await commands.set_one("kit-demo", "gruppo-luci", False)
    await commands.set_one("kit-demo", "luce-2", True)
    assert await is_on(gateway, "luce-2")


async def test_first_call_on_many_lights_only_asks(gateway, commands):
    code, message = await ask(commands, ["luce-2", "luce-3"], True)
    assert code == "1001"
    assert "serve la conferma esplicita dell'utente" in message
    assert "accendere queste luci: Luce bagno (Bagno); Luce camera (Camera da letto)" in message
    assert "non richiamare lo strumento nello stesso turno" in message
    assert not await is_on(gateway, "luce-2")
    assert not await is_on(gateway, "luce-3")


async def test_confirmation_after_the_user_answer(gateway, commands, clock):
    code, _ = await ask(commands)
    clock.now += MIN_CONFIRMATION_SECONDS
    done = await commands.set_many("kit-demo", ALL, False, f" {code} ")
    assert [command.id for command in done] == ALL
    assert [await is_on(gateway, light) for light in ALL] == [False, False, False]
    # Il codice vale una volta sola, e dopo un comando confermato una luce singola è libera.
    await ask(commands, code=code)
    await commands.set_one("kit-demo", "luce-2", True)


async def test_confirmation_without_waiting_for_the_user(gateway, commands, clock):
    code, _ = await ask(commands)
    clock.now += MIN_CONFIRMATION_SECONDS - 1
    new_code, message = await ask(commands, code=code)
    assert new_code != code
    assert "la conferma è arrivata prima della risposta dell'utente" in message
    assert await is_on(gateway, "luce-1")
    # Il codice vecchio non vale più; quello nuovo vale dopo l'attesa.
    clock.now += MIN_CONFIRMATION_SECONDS
    await ask(commands, code=code)
    newest, _ = await ask(commands)
    clock.now += MIN_CONFIRMATION_SECONDS
    await commands.set_many("kit-demo", ALL, False, newest)
    assert not await is_on(gateway, "luce-1")


async def test_call_without_code_after_the_answer_repeats_the_code(gateway, commands, clock):
    # Quello visto al SAL del 2026-12-21 (decisione D107): dopo il sì dell'utente il servizio
    # AI richiama lo strumento senza codice e subito dopo con il codice ricevuto.
    code, _ = await ask(commands)
    clock.now += MIN_CONFIRMATION_SECONDS + 10
    same, message = await ask(commands)
    assert same == code
    assert "la conferma è già stata chiesta per spegnere queste luci: Luce soggiorno" in message
    assert "senza chiedergli di nuovo la conferma" in message
    assert "non richiamare lo strumento nello stesso turno" in message
    done = await commands.set_many("kit-demo", ALL, False, code)
    assert [command.id for command in done] == ALL
    assert not await is_on(gateway, "luce-1")


async def test_call_without_code_keeps_the_minimum_time(gateway, commands, clock):
    code, _ = await ask(commands)
    clock.now += 1
    assert (await ask(commands))[0] == code
    # Nello stesso turno il codice resta troppo presto: rifiuto e codice nuovo.
    new_code, message = await ask(commands, code=code)
    assert new_code != code
    assert "la conferma è arrivata prima della risposta dell'utente" in message
    assert await is_on(gateway, "luce-1")
    clock.now += MIN_CONFIRMATION_SECONDS - 1
    assert (await ask(commands))[0] == new_code
    await ask(commands, code=new_code)
    assert await is_on(gateway, "luce-1")


@pytest.mark.parametrize(
    ("ids", "on", "wait"),
    [
        (["luce-1", "luce-2"], False, 0.0),
        (ALL, True, 0.0),
        (ALL, False, CODE_TTL_SECONDS),
    ],
    ids=["altre-luci", "altro-comando", "codice-scaduto"],
)
async def test_call_without_code_on_another_request_gives_a_new_code(
    commands, clock, ids, on, wait
):
    code, _ = await ask(commands)
    clock.now += wait
    new_code, message = await ask(commands, ids, on)
    assert new_code != code
    assert "serve la conferma esplicita dell'utente" in message
    # Il codice vecchio non vale più.
    clock.now += MIN_CONFIRMATION_SECONDS
    await ask(commands, code=code)


@pytest.mark.parametrize(
    ("ids", "on"),
    [(["luce-1", "luce-2"], False), (ALL, True)],
    ids=["altre-luci", "altro-comando"],
)
async def test_code_is_valid_only_for_the_same_request(gateway, commands, clock, ids, on):
    code, _ = await ask(commands)
    clock.now += MIN_CONFIRMATION_SECONDS
    await ask(commands, ids, on, code)
    assert await is_on(gateway, "luce-1")


async def test_code_expires(commands, clock):
    code, _ = await ask(commands)
    clock.now += CODE_TTL_SECONDS
    await ask(commands, code=code)


async def test_invented_code_is_refused(gateway, commands, clock):
    clock.now += MIN_CONFIRMATION_SECONDS
    await ask(commands, code="1234")
    assert await is_on(gateway, "luce-1")


async def test_duplicates_are_removed(commands, clock):
    code, message = await ask(commands, ["luce-1", "luce-2", "luce-1"])
    assert message.count("Luce soggiorno") == 1
    clock.now += MIN_CONFIRMATION_SECONDS
    done = await commands.set_many("kit-demo", ["luce-1", "luce-2"], False, code)
    assert [command.id for command in done] == ["luce-1", "luce-2"]


async def test_single_light_in_the_list_needs_no_confirmation(gateway, commands):
    done = await commands.set_many("kit-demo", ["luce-2"], True)
    assert [command.id for command in done] == ["luce-2"]
    assert await is_on(gateway, "luce-2")


async def test_single_light_soon_after_another_needs_confirmation(gateway, commands, clock):
    await commands.set_one("kit-demo", "luce-1", False)
    code, message = await ask(commands, ["luce-2"], True)
    assert "accendere questa luce: Luce bagno (Bagno)" in message
    clock.now += MIN_CONFIRMATION_SECONDS
    await commands.set_many("kit-demo", ["luce-2"], True, code)
    assert await is_on(gateway, "luce-2")


async def test_groups_and_unknown_ids_are_refused_before_any_command(gateway, commands):
    with pytest.raises(NotFoundError, match="gruppo-luci, luce-9") as error:
        await commands.set_many("kit-demo", ["luce-2", "gruppo-luci", "luce-9"], True)
    assert "i gruppi di funzioni non sono ammessi" in str(error.value)
    assert not await is_on(gateway, "luce-2")


async def test_empty_list_is_refused(commands):
    with pytest.raises(GatewayError, match="almeno una luce"):
        await commands.set_many("kit-demo", [], True)


def test_default_codes_have_four_digits(gateway):
    code = LightCommands(gateway)._new_code()
    assert len(code) == 4 and code.isdigit()


class _FailingGateway(FakeGateway):
    def __init__(self, failing: str) -> None:
        demo = FakeGateway.with_demo_data()
        super().__init__(list(demo._installations.values()))
        self.failing = failing

    async def set_light_state(self, installation_id, light_id, on):
        if light_id == self.failing:
            raise GatewayError("Il servizio KNX IoT non risponde.")
        return await super().set_light_state(installation_id, light_id, on)


async def confirmed(commands, clock, ids):
    code, _ = await ask(commands, ids)
    clock.now += MIN_CONFIRMATION_SECONDS
    return await commands.set_many("kit-demo", ids, False, code)


async def test_partial_failure_says_what_was_done(clock, codes):
    commands = LightCommands(_FailingGateway("luce-2"), clock=clock, new_code=codes)
    with pytest.raises(GatewayError) as error:
        await confirmed(commands, clock, ALL)
    message = str(error.value)
    assert message.startswith("Comando eseguito solo su: Luce soggiorno.")
    assert "Non eseguito su 'Luce bagno': Il servizio KNX IoT non risponde." in message


async def test_failure_on_the_first_light_is_reported_as_is(clock, codes):
    commands = LightCommands(_FailingGateway("luce-1"), clock=clock, new_code=codes)
    with pytest.raises(GatewayError, match="^Il servizio KNX IoT non risponde.$"):
        await confirmed(commands, clock, ["luce-1", "luce-2"])
