"""Server MCP di AURA: espone le operazioni sull'impianto come strumenti MCP."""

from collections.abc import Awaitable
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from aura import __version__
from aura.commands import LightCommands
from aura.domain import AccessStatus, Function, Installation, Light, LightCommand, LightState
from aura.errors import GatewayError
from aura.gateway import InstallationGateway

__all__ = ["build_server"]

_INSTRUCTIONS = (
    "AURA permette di consultare gli impianti domotici Vimar dell'utente e di accendere o "
    "spegnere le luci. "
    "Per rispondere su un dispositivo, trova prima l'impianto con list_installations "
    "e la luce con list_lights, poi usa gli id restituiti: non inventarli. "
    "Per sapere quali dispositivi ci sono in un ambiente usa list_functions. "
    "Per accendere o spegnere una luce usa set_light_state e riferisci all'utente l'esito; "
    "se ti serve lo stato effettivo, rileggilo con get_light_state. "
    "Riferisci solo gli stati letti con get_light_state: non dedurli dai comandi né da altre "
    "luci. "
    "Se più luci corrispondono alla richiesta, chiedi all'utente quale intende. "
    "Per più luci insieme (per esempio tutte le luci di un ambiente o della casa) usa "
    "set_lights_state: la prima chiamata non esegue il comando e restituisce le luci e un "
    "codice; elenca le luci, chiedi conferma esplicita all'utente e aspetta la sua "
    "risposta; solo dopo il suo sì richiama lo strumento con il confirmation_code già "
    "ricevuto, senza chiedere di nuovo la conferma. "
    "Se la richiesta è implicita (per esempio «qui è buio»), proponi una sola azione e "
    "eseguila solo dopo la scelta esplicita dell'utente. "
    "I gruppi di funzioni (is_group) non sono luci singole: AURA non ne legge lo stato e "
    "non li comanda. "
    "Se una richiesta fallisce per un problema di accesso, verifica con check_access."
)

# Strumenti di lettura: non modificano l'impianto.
_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}
# Comando su una luce: modifica l'impianto, ma si annulla con il comando opposto e
# ripeterlo non cambia il risultato.
_COMMAND = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True}

_InstallationId = Annotated[
    str, Field(description="Id dell'impianto, come restituito da list_installations.")
]
_LightId = Annotated[str, Field(description="Id della luce, come restituito da list_lights.")]
_LightIds = Annotated[
    list[str],
    Field(
        description="Id delle luci, come restituiti da list_lights (i gruppi non sono ammessi).",
        min_length=1,
    ),
]
_On = Annotated[bool, Field(description="true per accendere la luce, false per spegnerla.")]
_OnMany = Annotated[bool, Field(description="true per accendere le luci, false per spegnerle.")]
_ConfirmationCode = Annotated[
    str,
    Field(
        description=(
            "Codice restituito dalla chiamata precedente, da passare solo dopo che l'utente "
            "ha risposto sì in un suo messaggio. Alla prima chiamata lascialo vuoto."
        )
    ),
]


async def _call[T](operation: Awaitable[T]) -> T:
    """Esegue un'operazione sull'impianto e traduce gli errori del dominio in errori MCP."""
    try:
        return await operation
    except GatewayError as error:
        raise ToolError(str(error)) from error
    except NotImplementedError as error:
        raise ToolError("Funzione non ancora disponibile con la configurazione attuale.") from error


def build_server(gateway: InstallationGateway, *, commands: LightCommands | None = None) -> FastMCP:
    """Crea il server MCP che usa l'implementazione dell'impianto ricevuta.

    `commands` permette ai test di controllare il tempo e i codici della conferma.
    """
    commands = commands or LightCommands(gateway)
    mcp = FastMCP(
        name="AURA",
        instructions=_INSTRUCTIONS,
        version=__version__,
        mask_error_details=True,
    )

    @mcp.tool(annotations=_READ_ONLY)
    async def check_access() -> AccessStatus:
        """Verifica se AURA riesce ad accedere agli impianti dell'utente."""
        return await _call(gateway.check_access())

    @mcp.tool(annotations=_READ_ONLY)
    async def list_installations() -> list[Installation]:
        """Elenca gli impianti domotici a cui l'utente ha accesso."""
        return await _call(gateway.list_installations())

    @mcp.tool(annotations=_READ_ONLY)
    async def list_functions(installation_id: _InstallationId) -> list[Function]:
        """Elenca le funzioni dell'impianto (luci, tapparelle, termostati...) con l'ambiente."""
        return await _call(gateway.list_functions(installation_id))

    @mcp.tool(annotations=_READ_ONLY)
    async def list_lights(installation_id: _InstallationId) -> list[Light]:
        """Elenca le luci singole di un impianto, con il nome e l'ambiente in cui si trovano.

        I gruppi di funzioni, come il gruppo luci, non sono nell'elenco.
        """
        return await _call(gateway.list_lights(installation_id))

    @mcp.tool(annotations=_READ_ONLY)
    async def get_light_state(installation_id: _InstallationId, light_id: _LightId) -> LightState:
        """Indica se una luce singola dell'impianto è accesa o spenta.

        I gruppi di funzioni non sono ammessi: AURA non ne legge lo stato.
        """
        return await _call(gateway.get_light_state(installation_id, light_id))

    @mcp.tool(annotations=_COMMAND)
    async def set_light_state(
        installation_id: _InstallationId, light_id: _LightId, on: _On
    ) -> LightCommand:
        """Accende o spegne una sola luce dell'impianto e restituisce l'esito del comando.

        Per più luci insieme usa set_lights_state, che richiede la conferma dell'utente. Per
        una richiesta implicita (per esempio «qui è buio») proponi prima l'azione e chiamalo
        solo dopo il sì dell'utente.
        """
        return await _call(commands.set_one(installation_id, light_id, on))

    @mcp.tool(annotations=_COMMAND)
    async def set_lights_state(
        installation_id: _InstallationId,
        light_ids: _LightIds,
        on: _OnMany,
        confirmation_code: _ConfirmationCode = "",
    ) -> list[LightCommand]:
        """Accende o spegne più luci dell'impianto insieme, per esempio tutte le luci della casa.

        La prima chiamata non esegue il comando: restituisce le luci da far confermare e un
        codice. Chiedi conferma all'utente e aspetta la sua risposta; solo dopo il suo sì
        richiama lo strumento con le stesse luci e confirmation_code, usando il codice già
        ricevuto.
        """
        return await _call(commands.set_many(installation_id, light_ids, on, confirmation_code))

    return mcp
