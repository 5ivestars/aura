"""Modello del dominio usato dal server MCP.

Le classi non dipendono dalla fonte dei dati: le usano sia l'impianto simulato
sia l'adattatore verso le KNX IoT 3rd Party API.
"""

from dataclasses import dataclass

__all__ = [
    "AccessStatus",
    "Function",
    "Installation",
    "Light",
    "LightCommand",
    "LightState",
    "command_detail",
    "group_message",
]


@dataclass(frozen=True)
class AccessStatus:
    """Esito della verifica di accesso agli impianti dell'utente."""

    connected: bool
    detail: str


@dataclass(frozen=True)
class Installation:
    """Impianto domotico a cui l'utente ha accesso."""

    id: str
    name: str


@dataclass(frozen=True)
class Light:
    """Luce di un impianto, con l'ambiente in cui si trova."""

    id: str
    name: str
    room: str


@dataclass(frozen=True)
class LightState:
    """Stato di una luce in un certo momento."""

    id: str
    name: str
    room: str
    is_on: bool


@dataclass(frozen=True)
class LightCommand:
    """Esito di un comando di accensione o spegnimento inviato a una luce.

    `requested_on` è lo stato chiesto; quello effettivo si legge con `get_light_state`,
    perché l'impianto può aggiornarlo qualche istante dopo il comando.
    """

    id: str
    name: str
    room: str
    requested_on: bool
    detail: str


@dataclass(frozen=True)
class Function:
    """Funzione dell'impianto (una luce, una tapparella, un termostato...).

    `types` riporta i tipi indicati dall'impianto (per KNX, il campo `@type`):
    servono a capire come l'impianto classifica le sue funzioni. Un gruppo di funzioni
    (per esempio il gruppo luci) comanda più dispositivi insieme: non è una luce singola.
    """

    id: str
    name: str
    room: str
    is_light: bool
    types: tuple[str, ...] = ()
    is_group: bool = False


def command_detail(on: bool) -> str:
    """Esito di un comando accettato dall'impianto, uguale per tutte le implementazioni."""
    action = "accesa" if on else "spenta"
    return (
        f"Comando accettato dall'impianto: la luce viene {action}. Lo stato effettivo si "
        "legge con get_light_state dopo qualche secondo."
    )


def group_message(name: str) -> str:
    """Errore per un gruppo di funzioni trattato come una luce singola (decisione D94)."""
    return (
        f"'{name}' è un gruppo di funzioni, non una luce singola: AURA non ne legge lo stato "
        "e non lo comanda. Non dire all'utente se il gruppo è acceso o spento; lo stato delle "
        "luci singole si legge con get_light_state sulle luci di list_lights."
    )
