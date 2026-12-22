"""Client HTTP per le KNX IoT 3rd Party API (v2.1.0).

Si occupa del formato JSON:API (`application/vnd.api+json`), della paginazione
(`page[number]` è il numero di pagine da saltare, `page[size]` gli elementi per pagina),
della scrittura dei valori dei punti dati (`PUT /datapoints/values`, scope `write`),
del token Bearer e della traduzione degli errori HTTP in errori del dominio.
I messaggi degli errori non contengono indirizzi, token o risposte del server.
"""

import json
import logging
from typing import Any

import httpx2

from aura.config import KnxSettings
from aura.errors import AccessDeniedError, GatewayError, NotFoundError
from aura.http_trace import trace_hooks
from aura.knx_auth import TokenProvider, create_token_provider

__all__ = [
    "DATAPOINT_VALUES_PATH",
    "WELL_KNOWN_PATH",
    "JsonObject",
    "KnxApiClient",
    "UnsupportedOperationError",
]

_logger = logging.getLogger(__name__)

_MEDIA_TYPE = "application/vnd.api+json"
# Documento di scoperta: alla radice dell'host, senza la base delle API (getWellKnownCore).
WELL_KNOWN_PATH = "/.well-known/knx"
_WELL_KNOWN_ACCEPT = "application/json, application/vnd.api+json"
_PAGE_SIZE = 100
_MAX_PAGES = 100
# Scrittura dei valori dei punti dati (operazione updateDatapoints della specifica).
DATAPOINT_VALUES_PATH = "/datapoints/values"

type JsonObject = dict[str, Any]


class UnsupportedOperationError(GatewayError):
    """Il servizio non offre l'operazione richiesta (HTTP 405 o 501)."""


class KnxApiClient:
    """Legge le risorse delle KNX IoT 3rd Party API e scrive i valori dei punti dati."""

    def __init__(
        self,
        settings: KnxSettings,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        tokens: TokenProvider | None = None,
    ) -> None:
        self._http = httpx2.AsyncClient(
            base_url=settings.base_url,
            timeout=settings.timeout,
            transport=transport,
            headers={"Accept": _MEDIA_TYPE},
            event_hooks=trace_hooks() if settings.http_trace else None,
        )
        if settings.http_trace:
            _logger.warning(
                "Traccia HTTP attiva (AURA_KNX_HTTP_TRACE): il log contiene indirizzi e risposte "
                "del servizio KNX IoT, con i segreti nascosti. Disattivarla finite le prove."
            )
        self._tokens = tokens or create_token_provider(settings, self._http)

    async def aclose(self) -> None:
        """Chiude le connessioni aperte."""
        await self._http.aclose()

    @property
    def origin(self) -> str:
        """Schema e host dell'URL base, senza percorso (per /.well-known/knx)."""
        url = self._http.base_url
        return f"{url.scheme}://{url.netloc.decode('ascii')}"

    async def get_well_known(self) -> JsonObject:
        """Documento /.well-known/knx alla radice dell'host: versioni, base e collegamenti."""
        return await self._get(f"{self.origin}{WELL_KNOWN_PATH}", accept=_WELL_KNOWN_ACCEPT)

    async def probe(self, url: str) -> tuple[int, int | None]:
        """Stato HTTP e numero di elementi di una risorsa, senza sollevare errori HTTP.

        Serve alla diagnosi (aura-knx-discover): non restituisce i dati della risposta.
        """
        response = await self._send(url, None)
        if response.status_code == 401 and self._tokens.invalidate():
            response = await self._send(url, None)
        if not 200 <= response.status_code < 300:
            return response.status_code, None
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return response.status_code, None
        data = body.get("data")
        count = _collection_total(body)
        if count is None and isinstance(data, list):
            count = len(data)
        elif count is None and isinstance(data, dict):
            count = 1
        return response.status_code, count

    async def get_item(self, path: str) -> JsonObject | None:
        """Legge una singola risorsa; None se il server dice che non c'è (`data` nullo)."""
        data = (await self._get(path)).get("data")
        if data is None:
            return None
        if not isinstance(data, dict):
            raise GatewayError("Risposta non valida dal servizio KNX IoT.")
        return data

    async def get_collection(self, path: str) -> list[JsonObject]:
        """Legge tutti gli elementi di una collezione, pagina per pagina."""
        items: list[JsonObject] = []
        for page in range(_MAX_PAGES):
            body = await self._get(path, {"page[number]": page, "page[size]": _PAGE_SIZE})
            data = body.get("data")
            if not isinstance(data, list):
                raise GatewayError("Risposta non valida dal servizio KNX IoT.")
            items.extend(item for item in data if isinstance(item, dict))
            total = _collection_total(body)
            if not data or total is None or len(items) >= total:
                break
        return items

    async def put_datapoint_values(self, values: dict[str, str]) -> None:
        """Scrive i valori indicati (id del punto dati -> valore come testo).

        Il servizio risponde 204 se ha eseguito il comando, 202 se lo ha accettato e lo
        esegue poco dopo: in entrambi i casi il comando è andato a buon fine.
        """
        body = {
            "data": [
                {"id": datapoint_id, "type": "datapoint", "attributes": {"value": value}}
                for datapoint_id, value in values.items()
            ]
        }
        content = json.dumps(body).encode()
        response = await self._send(DATAPOINT_VALUES_PATH, None, method="PUT", content=content)
        if response.status_code == 401 and self._tokens.invalidate():
            response = await self._send(DATAPOINT_VALUES_PATH, None, method="PUT", content=content)
        _raise_for_status(response, write=True)

    async def _get(
        self, path: str, params: dict[str, int] | None = None, *, accept: str | None = None
    ) -> JsonObject:
        response = await self._send(path, params, accept)
        if response.status_code == 401 and self._tokens.invalidate():
            response = await self._send(path, params, accept)
        _raise_for_status(response)
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise GatewayError("Risposta non valida dal servizio KNX IoT.")
        return body

    async def _send(
        self,
        path: str,
        params: dict[str, int] | None,
        accept: str | None = None,
        *,
        method: str = "GET",
        content: bytes | None = None,
    ) -> httpx2.Response:
        token = await self._tokens.get_token()
        headers = {"Authorization": f"Bearer {token}"}
        if accept:
            headers["Accept"] = accept
        if content is not None:
            headers["Content-Type"] = _MEDIA_TYPE
        try:
            response = await self._http.request(
                method, path, params=params, headers=headers, content=content
            )
        except httpx2.TimeoutException as error:
            raise GatewayError("Il servizio KNX IoT non risponde (timeout).") from error
        except httpx2.RequestError as error:
            _logger.warning("Richiesta al servizio KNX IoT non riuscita: %r", error)
            raise GatewayError("Impossibile raggiungere il servizio KNX IoT.") from error
        _logger.debug("%s %s -> HTTP %d", method, path, response.status_code)
        return response


def _collection_total(body: JsonObject) -> int | None:
    """Numero totale di elementi dichiarato in `meta.collection.total`, se c'è."""
    meta = body.get("meta")
    collection = meta.get("collection") if isinstance(meta, dict) else None
    total = collection.get("total") if isinstance(collection, dict) else None
    if isinstance(total, int) and not isinstance(total, bool):
        return total
    return None


def _raise_for_status(response: httpx2.Response, *, write: bool = False) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return
    _log_server_error(response)
    if status == 401:
        raise AccessDeniedError("Accesso negato dal servizio KNX IoT: token non valido o scaduto.")
    if status == 403 and write:
        raise AccessDeniedError(
            "Permessi insufficienti per i comandi sul servizio KNX IoT: serve lo scope 'write' "
            "in AURA_KNX_SCOPE e poi un nuovo login con aura-knx-login."
        )
    if status == 403:
        raise AccessDeniedError(
            "Permessi insufficienti sul servizio KNX IoT: serve almeno lo scope 'read'."
        )
    if status == 404:
        raise NotFoundError("Elemento non trovato sul servizio KNX IoT.")
    if status in (400, 409, 422) and write:
        raise GatewayError("Il servizio KNX IoT ha rifiutato il valore del comando.")
    if status in (405, 501):
        raise UnsupportedOperationError("Operazione non supportata dal servizio KNX IoT.")
    if status == 429:
        raise GatewayError("Troppe richieste al servizio KNX IoT: riprovare tra poco.")
    raise GatewayError(f"Il servizio KNX IoT ha risposto con l'errore HTTP {status}.")


def _log_server_error(response: httpx2.Response) -> None:
    """Scrive nei log del server il primo errore JSON:API, che non va mostrato all'utente."""
    try:
        errors = response.json().get("errors")
        first = errors[0] if isinstance(errors, list) and errors else {}
    except ValueError, AttributeError, TypeError:
        first = {}
    title = first.get("title", "") if isinstance(first, dict) else ""
    detail = first.get("detail", "") if isinstance(first, dict) else ""
    _logger.warning(
        "Errore HTTP %d dal servizio KNX IoT su %s: %s %s",
        response.status_code,
        response.request.url.path,
        title,
        detail,
    )
