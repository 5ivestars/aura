"""Comandi sulle luci, con la conferma dell'utente per più luci insieme (decisione D88).

La conferma la chiede il servizio AI all'utente e AURA non può leggerla, ma la rende
obbligatoria e impossibile da saltare nello stesso turno:

- un comando su più luci non viene eseguito alla prima chiamata: AURA restituisce le
  luci da far confermare e un codice, da usare nella chiamata successiva;
- il codice vale solo per le stesse luci e solo dopo qualche secondo, il tempo minimo
  perché l'utente legga la domanda e risponda: un servizio AI che lo riusa subito, senza
  aspettare la risposta, riceve un nuovo rifiuto e un codice nuovo;
- se il servizio AI richiama lo strumento sulle stesse luci senza il codice, AURA ripete il
  codice già dato, senza far ripartire il tempo minimo: così la conferma non viene chiesta
  una seconda volta all'utente che ha già risposto (decisione D107);
- un comando su una luce diversa subito dopo un altro (il modo in cui un servizio AI
  comanderebbe "tutte le luci" una alla volta) viene rifiutato e rimandato a
  `set_lights_state`, cioè alla conferma.
"""

import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from aura.domain import Light, LightCommand
from aura.errors import GatewayError, NotFoundError
from aura.gateway import InstallationGateway

__all__ = [
    "CODE_TTL_SECONDS",
    "CONFIRMATION_WINDOW_SECONDS",
    "MIN_CONFIRMATION_SECONDS",
    "ConfirmationRequiredError",
    "LightCommands",
]

# Entro questo tempo un comando su un'altra luce è considerato parte della stessa richiesta.
CONFIRMATION_WINDOW_SECONDS = 20.0
# Tempo minimo tra il rifiuto con il codice e la conferma: l'utente deve leggere e rispondere.
MIN_CONFIRMATION_SECONDS = 5.0
# Durata del codice di conferma.
CODE_TTL_SECONDS = 300.0

_SPLIT_MESSAGE = (
    "Comando non eseguito: hai appena comandato un'altra luce, e un comando su più luci "
    "richiede la conferma esplicita dell'utente. Usa set_lights_state con tutte le luci da "
    "comandare: ti dirà cosa chiedere all'utente."
)


class ConfirmationRequiredError(GatewayError):
    """Comando su più luci senza la conferma esplicita dell'utente."""


@dataclass(frozen=True)
class _Command:
    installation_id: str
    light_id: str
    at: float


@dataclass(frozen=True)
class _Pending:
    request: tuple[str, tuple[str, ...], bool]
    code: str
    issued_at: float


def _new_code() -> str:
    return str(1000 + secrets.randbelow(9000))


class LightCommands:
    """Esegue i comandi sulle luci attraverso il gateway, controllando la conferma."""

    def __init__(
        self,
        gateway: InstallationGateway,
        *,
        clock: Callable[[], float] = time.monotonic,
        new_code: Callable[[], str] = _new_code,
    ) -> None:
        self._gateway = gateway
        self._clock = clock
        self._new_code = new_code
        self._last: _Command | None = None
        self._pending: _Pending | None = None

    async def set_one(self, installation_id: str, light_id: str, on: bool) -> LightCommand:
        """Comanda una luce; rifiuta se segue da poco il comando su un'altra luce."""
        if self._follows_other_light(installation_id, light_id):
            raise ConfirmationRequiredError(_SPLIT_MESSAGE)
        return await self._run_one(installation_id, light_id, on)

    async def set_many(
        self,
        installation_id: str,
        light_ids: Sequence[str],
        on: bool,
        confirmation_code: str = "",
    ) -> list[LightCommand]:
        """Comanda una o più luci; per più luci serve il codice di una conferma precedente."""
        ids = tuple(dict.fromkeys(light_ids))
        if not ids:
            raise GatewayError("Indica almeno una luce, con gli id restituiti da list_lights.")
        lights = await self._lights(installation_id, ids)
        if len(ids) == 1 and not self._follows_other_light(installation_id, ids[0]):
            return [await self._run_one(installation_id, ids[0], on)]
        request = (installation_id, ids, on)
        self._check_confirmation(request, confirmation_code.strip(), lights)
        self._pending = None
        self._last = None
        return await self._run(installation_id, lights, on)

    async def _lights(self, installation_id: str, ids: tuple[str, ...]) -> list[Light]:
        known = {light.id: light for light in await self._gateway.list_lights(installation_id)}
        unknown = [light_id for light_id in ids if light_id not in known]
        if unknown:
            raise NotFoundError(
                f"Non sono luci singole dell'impianto '{installation_id}': {', '.join(unknown)}. "
                "Usa gli id restituiti da list_lights: i gruppi di funzioni non sono ammessi."
            )
        return [known[light_id] for light_id in ids]

    def _check_confirmation(
        self, request: tuple[str, tuple[str, ...], bool], code: str, lights: list[Light]
    ) -> None:
        pending, now = self._pending, self._clock()
        too_early = False
        if (
            pending is not None
            and request == pending.request
            and now - pending.issued_at < CODE_TTL_SECONDS
        ):
            if not code:
                # La conferma è già stata chiesta: stesso codice e stesso tempo minimo.
                raise ConfirmationRequiredError(
                    _already_asked_message(lights, request[2], pending.code)
                )
            if code == pending.code:
                if now - pending.issued_at >= MIN_CONFIRMATION_SECONDS:
                    return
                too_early = True
        self._pending = _Pending(request, self._new_code(), now)
        raise ConfirmationRequiredError(
            _confirmation_message(lights, request[2], self._pending.code, too_early=too_early)
        )

    def _follows_other_light(self, installation_id: str, light_id: str) -> bool:
        last = self._last
        return (
            last is not None
            and last.installation_id == installation_id
            and last.light_id != light_id
            and self._clock() - last.at < CONFIRMATION_WINDOW_SECONDS
        )

    async def _run_one(self, installation_id: str, light_id: str, on: bool) -> LightCommand:
        previous = self._last
        # Registrato prima di attendere l'impianto: vale anche per chiamate in parallelo.
        self._last = _Command(installation_id, light_id, self._clock())
        try:
            return await self._gateway.set_light_state(installation_id, light_id, on)
        except GatewayError:
            self._last = previous
            raise

    async def _run(self, installation_id: str, lights: list[Light], on: bool) -> list[LightCommand]:
        done: list[LightCommand] = []
        for light in lights:
            try:
                done.append(await self._gateway.set_light_state(installation_id, light.id, on))
            except GatewayError as error:
                if not done:
                    raise
                names = ", ".join(command.name for command in done)
                raise GatewayError(
                    f"Comando eseguito solo su: {names}. Non eseguito su '{light.name}': {error}"
                ) from error
        return done


def _what(lights: list[Light], on: bool) -> str:
    action = "accendere" if on else "spegnere"
    names = "; ".join(f"{light.name} ({light.room})" for light in lights)
    return f"{action} {'queste luci' if len(lights) > 1 else 'questa luce'}: {names}"


def _confirmation_message(lights: list[Light], on: bool, code: str, *, too_early: bool) -> str:
    reason = (
        "la conferma è arrivata prima della risposta dell'utente"
        if too_early
        else "serve la conferma esplicita dell'utente"
    )
    return (
        f"Comando non eseguito: {reason}. Chiedi all'utente se vuole {_what(lights, on)}. "
        "Poi fermati e aspetta la sua risposta: non richiamare lo strumento nello stesso "
        "turno. Solo se l'utente risponde sì, richiama set_lights_state con le stesse luci e "
        f'confirmation_code="{code}".'
    )


def _already_asked_message(lights: list[Light], on: bool, code: str) -> str:
    return (
        "Comando non eseguito: manca confirmation_code, e la conferma è già stata chiesta "
        f"per {_what(lights, on)}. Se l'utente ha già risposto sì, richiama set_lights_state "
        f'con le stesse luci e confirmation_code="{code}", senza chiedergli di nuovo la '
        "conferma. Se non ha ancora risposto, fermati e aspetta la sua risposta: non "
        "richiamare lo strumento nello stesso turno."
    )
