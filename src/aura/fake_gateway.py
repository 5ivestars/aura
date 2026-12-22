"""Impianto simulato in memoria, per lo sviluppo e per i test automatici.

I dati di esempio riprendono il kit View Wireless fornito da Vimar: un impianto
con quattro ambienti (Ingresso, Soggiorno, Bagno, Camera da letto), tre luci, il
gruppo luci dell'intero impianto e gli altri dispositivi del kit. Nomi, identificativi
e stati sono inventati; come tipi compaiono solo quelli degli esempi della specifica
KNX IoT 3rd Party API.
"""

from dataclasses import dataclass, field

from aura.domain import (
    AccessStatus,
    Function,
    Installation,
    Light,
    LightCommand,
    LightState,
    command_detail,
    group_message,
)
from aura.errors import AccessDeniedError, GatewayError, NotFoundError

__all__ = ["FakeGateway"]

_LIGHT_TYPE = "knx:switchLight"
# Come nel kit, il gruppo luci comprende le luci di tutti gli ambienti.
_WHOLE_INSTALLATION = "Intero impianto"


@dataclass
class _FakeInstallation:
    installation: Installation
    functions: dict[str, Function] = field(default_factory=dict)
    light_states: dict[str, bool] = field(default_factory=dict)

    def add(self, function: Function, *, is_on: bool = False) -> None:
        self.functions[function.id] = function
        if function.is_light:
            self.light_states[function.id] = is_on


class FakeGateway:
    """Implementazione di `InstallationGateway` che tiene i dati in memoria."""

    def __init__(self, installations: list[_FakeInstallation], *, connected: bool = True) -> None:
        self._installations = {item.installation.id: item for item in installations}
        self._connected = connected

    @classmethod
    def with_demo_data(cls, *, connected: bool = True) -> FakeGateway:
        """Crea un impianto simulato con la disposizione del kit Vimar."""
        demo = _FakeInstallation(Installation(id="kit-demo", name="Kit View Wireless (simulato)"))
        for function_id, name, room, types in (
            ("porta", "Porta d'ingresso", "Ingresso", ("knx:switching",)),
            ("termostato", "Termostato", "Soggiorno", ()),
            ("tapparella", "Tapparella camera", "Camera da letto", ()),
            ("allarme", "Pulsante allarme", "Camera da letto", ()),
        ):
            demo.add(Function(id=function_id, name=name, room=room, is_light=False, types=types))
        for light_id, name, room, is_on in (
            ("luce-1", "Luce soggiorno", "Soggiorno", True),
            ("luce-2", "Luce bagno", "Bagno", False),
            ("luce-3", "Luce camera", "Camera da letto", False),
        ):
            light = Function(id=light_id, name=name, room=room, is_light=True, types=(_LIGHT_TYPE,))
            demo.add(light, is_on=is_on)
        group = Function(
            id="gruppo-luci",
            name="Tutte le luci",
            room=_WHOLE_INSTALLATION,
            is_light=False,
            types=(_LIGHT_TYPE,),
            is_group=True,
        )
        demo.add(group)
        return cls([demo], connected=connected)

    async def check_access(self) -> AccessStatus:
        if not self._connected:
            return AccessStatus(connected=False, detail="Impianto simulato non raggiungibile.")
        return AccessStatus(connected=True, detail="Impianto simulato raggiungibile.")

    async def list_installations(self) -> list[Installation]:
        self._ensure_connected()
        return [item.installation for item in self._installations.values()]

    async def list_functions(self, installation_id: str) -> list[Function]:
        return list(self._get_installation(installation_id).functions.values())

    async def list_lights(self, installation_id: str) -> list[Light]:
        installation = self._get_installation(installation_id)
        return [
            Light(id=item.id, name=item.name, room=item.room)
            for item in installation.functions.values()
            if item.is_light
        ]

    async def get_light_state(self, installation_id: str, light_id: str) -> LightState:
        installation, light = self._get_light(installation_id, light_id)
        return LightState(
            id=light.id, name=light.name, room=light.room, is_on=installation.light_states[light_id]
        )

    async def set_light_state(self, installation_id: str, light_id: str, on: bool) -> LightCommand:
        installation, light = self._get_light(installation_id, light_id)
        installation.light_states[light_id] = on
        return LightCommand(
            id=light.id,
            name=light.name,
            room=light.room,
            requested_on=on,
            detail=command_detail(on),
        )

    def _get_light(self, installation_id: str, light_id: str) -> tuple[_FakeInstallation, Function]:
        installation = self._get_installation(installation_id)
        function = installation.functions.get(light_id)
        if function is not None and function.is_group:
            raise GatewayError(group_message(function.name))
        if light_id not in installation.light_states or function is None:
            raise NotFoundError(
                f"La luce '{light_id}' non esiste nell'impianto '{installation_id}'."
            )
        return installation, function

    def _ensure_connected(self) -> None:
        if not self._connected:
            raise AccessDeniedError("Accesso agli impianti non disponibile.")

    def _get_installation(self, installation_id: str) -> _FakeInstallation:
        self._ensure_connected()
        installation = self._installations.get(installation_id)
        if installation is None:
            raise NotFoundError(f"L'impianto '{installation_id}' non esiste.")
        return installation
