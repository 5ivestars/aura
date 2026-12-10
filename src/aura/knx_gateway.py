"""Adattatore in sola lettura verso le KNX IoT 3rd Party API (v2.1.0).

Configurazione e credenziali arrivano solo da `config.env`. Mappa impianti (`/installations` o
`/sites`), funzioni (`/functions`), luci (`AURA_KNX_LIGHT_TYPES`) e stato dai datapoint.
"""

import asyncio
from typing import Any
from urllib.parse import quote

from aura.config import Settings
from aura.domain import AccessStatus, Function, Installation, Light, LightState
from aura.errors import GatewayError, NotFoundError
from aura.knx_client import JsonObject, KnxApiClient, UnsupportedOperationError

__all__ = ["NO_ROOM", "KnxIotGateway"]

NO_ROOM = "Senza ambiente"
_MAX_CONCURRENT_REQUESTS = 8
# Con /installations e /sites assenti di solito l'URL base è incompleto.
_BASE_URL_HINT = "Controllare AURA_KNX_BASE_URL con il comando aura-knx-discover."

_ON_VALUES = {"on", "true", "1", "acceso", "yes"}
_OFF_VALUES = {"off", "false", "0", "spento", "no"}
_STATUS_WORDS = ("stato", "status", "feedback", "info")


class KnxIotGateway:
    """Implementazione di `InstallationGateway` per l'impianto reale."""

    def __init__(self, settings: Settings, *, client: KnxApiClient | None = None) -> None:
        self._light_types = settings.knx.light_types
        self._client = client or KnxApiClient(settings.knx)
        self._limit = asyncio.Semaphore(_MAX_CONCURRENT_REQUESTS)

    async def check_access(self) -> AccessStatus:
        try:
            installations = await self.list_installations()
        except NotFoundError as error:
            detail = f"{error} {_BASE_URL_HINT}"
            return AccessStatus(connected=False, detail=detail)
        except GatewayError as error:
            return AccessStatus(connected=False, detail=str(error))
        count = len(installations)
        noun = "impianto disponibile" if count == 1 else "impianti disponibili"
        return AccessStatus(
            connected=True, detail=f"Accesso alle KNX IoT 3rd Party API riuscito: {count} {noun}."
        )

    async def list_installations(self) -> list[Installation]:
        items = await self._installation_items()
        return [Installation(id=item["id"], name=_title(item)) for item in items if _id(item)]

    async def list_functions(self, installation_id: str) -> list[Function]:
        await self._ensure_installation(installation_id)
        items = [item for item in await self._client.get_collection("/functions") if _id(item)]
        rooms = await asyncio.gather(*(self._room_of(item["id"]) for item in items))
        return [
            Function(
                id=item["id"],
                name=_title(item),
                room=room,
                is_light=self._is_light(item),
                types=_types(item),
            )
            for item, room in zip(items, rooms, strict=True)
        ]

    async def list_lights(self, installation_id: str) -> list[Light]:
        functions = await self.list_functions(installation_id)
        return [Light(id=f.id, name=f.name, room=f.room) for f in functions if f.is_light]

    async def get_light_state(self, installation_id: str, light_id: str) -> LightState:
        await self._ensure_installation(installation_id)
        not_found = f"La luce '{light_id}' non esiste nell'impianto '{installation_id}'."
        if not light_id.strip():
            raise NotFoundError(not_found)
        path = f"/functions/{quote(light_id, safe='')}"
        try:
            item, room, datapoints = await asyncio.gather(
                self._client.get_item(path),
                self._room_of(light_id),
                self._client.get_collection(f"{path}/datapoints"),
            )
        except NotFoundError:
            raise NotFoundError(not_found) from None
        if item is None or not self._is_light(item):
            raise NotFoundError(not_found)
        return LightState(id=light_id, name=_title(item), room=room, is_on=_light_is_on(datapoints))

    async def _installation_items(self) -> list[JsonObject]:
        try:
            items = await self._client.get_collection("/installations")
        except NotFoundError, UnsupportedOperationError:
            items = []
        return items or await self._client.get_collection("/sites")

    async def _ensure_installation(self, installation_id: str) -> None:
        ids = {item.get("id") for item in await self._installation_items()}
        if installation_id not in ids:
            raise NotFoundError(f"L'impianto '{installation_id}' non esiste.")

    async def _room_of(self, function_id: str) -> str:
        async with self._limit:
            try:
                location = await self._client.get_item(
                    f"/functions/{quote(function_id, safe='')}/location"
                )
            except NotFoundError:
                return NO_ROOM
        return _title(location) if location else NO_ROOM

    def _is_light(self, item: JsonObject) -> bool:
        trade = _attributes(item).get("tag:operatesForTrade")
        labels = [t.lower() for t in _types(item)]
        if isinstance(trade, str):
            labels.append(trade.lower())
        return any(term in label for label in labels for term in self._light_types)


def _id(item: JsonObject) -> bool:
    return isinstance(item.get("id"), str) and bool(item["id"])


def _attributes(item: JsonObject) -> JsonObject:
    attributes = item.get("attributes")
    return attributes if isinstance(attributes, dict) else {}


def _title(item: JsonObject) -> str:
    title = _attributes(item).get("title")
    return title if isinstance(title, str) and title.strip() else str(item.get("id", ""))


def _types(item: JsonObject) -> tuple[str, ...]:
    """Tipi della risorsa: `meta.@type` e gli altri campi di `meta` che finiscono per "type"."""
    meta = item.get("meta")
    if not isinstance(meta, dict):
        return ()
    types: list[str] = []
    for key, raw in meta.items():
        if isinstance(key, str) and (key == "@type" or key.lower().endswith("type")):
            types.extend(_strings(raw))
    return tuple(dict.fromkeys(types))


def _strings(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [value for value in raw if isinstance(value, str)]
    return []


def _datapoint_types(datapoint: JsonObject) -> list[str]:
    return [t.lower() for t in _strings(_attributes(datapoint).get("datapointType"))]


def _is_switch(datapoint: JsonObject) -> bool:
    return any("switch" in t or t.endswith("1.001") for t in _datapoint_types(datapoint))


def _is_scaling(datapoint: JsonObject) -> bool:
    unit = _attributes(datapoint).get("unit")
    is_percent = isinstance(unit, str) and ("percent" in unit.lower() or unit.strip() == "%")
    return is_percent or any("scaling" in t for t in _datapoint_types(datapoint))


def _status_rank(datapoint: JsonObject) -> int:
    """0 per i punti dati che sembrano di stato (sola lettura o nome da stato), 1 per gli altri."""
    attributes = _attributes(datapoint)
    text = " ".join(str(attributes.get(key, "")) for key in ("title", "description")).lower()
    if attributes.get("writable") is False or any(word in text for word in _STATUS_WORDS):
        return 0
    return 1


def _best(datapoints: list[JsonObject]) -> JsonObject | None:
    readable = [dp for dp in datapoints if _attributes(dp).get("readable") is not False]
    return min(readable, key=_status_rank) if readable else None


def _light_is_on(datapoints: list[JsonObject]) -> bool:
    switch = _best([dp for dp in datapoints if _is_switch(dp)])
    if switch is not None:
        return _parse_state(_attributes(switch).get("value"))
    level = _best([dp for dp in datapoints if _is_scaling(dp)])
    if level is not None:
        return _parse_state(_attributes(level).get("value"))
    # Alcuni servizi non indicano il tipo dei punti dati: vale quello di stato leggibile.
    state = _best([dp for dp in datapoints if not _datapoint_types(dp)])
    if state is not None:
        return _parse_state(_attributes(state).get("value"))
    raise GatewayError("Lo stato della luce non è leggibile: manca il punto dati di accensione.")


def _parse_state(value: Any) -> bool:
    """Interpreta il valore di un punto dati: on/off, true/false o un numero (acceso se > 0)."""
    if isinstance(value, list):
        value = value[0] if value else None
    if value is None:
        raise GatewayError("Lo stato della luce non è ancora disponibile.")
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value > 0
    text = str(value).strip().lower()
    if text in _ON_VALUES:
        return True
    if text in _OFF_VALUES:
        return False
    try:
        return float(text) > 0
    except ValueError:
        raise GatewayError("Valore dello stato della luce non riconosciuto.") from None
