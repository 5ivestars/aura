"""Finto servizio KNX IoT 3rd Party API, per provare l'adattatore senza rete né credenziali.

Le risposte seguono il formato degli esempi della specifica pubblica KNX IoT 3rd Party
API 2.1.0 (KNX Association, licenza MIT): JSON:API, `meta.collection` per le collezioni,
token Bearer dall'endpoint `/oauth/access`, scrittura dei valori con `PUT /datapoints/values`.
I dati imitano il kit Vimar con nomi inventati.
"""

import base64
import json
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx2

BASE_URL = "https://knx.example.test/api/v1"
TOKEN = "token-di-prova"
MEDIA_TYPE = "application/vnd.api+json"


def switch_datapoint(value: Any, *, writable: bool = True, title: str = "On/Off") -> dict:
    return {
        "type": "datapoint",
        "attributes": {
            "title": title,
            "readable": True,
            "writable": writable,
            "value": value,
            "valueType": "string",
            "datapointType": ["urn:knx:dpt.switch", "knx:switch"],
        },
    }


def scaling_datapoint(value: Any) -> dict:
    return {
        "type": "datapoint",
        "attributes": {
            "title": "Luminosità",
            "value": value,
            "unit": "unit:PERCENT",
            "datapointType": ["knx:scaling"],
        },
    }


class FakeKnxApi:
    """Risponde come un servizio KNX IoT; si configura dai test prima delle chiamate."""

    def __init__(self) -> None:
        self.installations: list[dict] = [_item("inst-1", "installation", "Casa di prova")]
        self.sites: list[dict] = []
        self.functions: dict[str, dict] = {}
        self.locations: dict[str, dict | None] = {}
        self.datapoints: dict[str, list[dict]] = {}
        self.valid_tokens = {TOKEN}
        self.statuses: dict[str, int] = {}
        self.raw_bodies: dict[str, bytes] = {}
        self.token_status = 200
        self.token_error: object = "invalid_client"
        self.token_payload: dict | None = None
        self.issued = 0
        self.requests: list[httpx2.Request] = []
        self.token_requests: list[dict[str, Any]] = []
        self.auth_codes = {"codice-1"}
        self.logout_status = 204
        self.logout_requests: list[dict[str, Any]] = []
        self.base_path = "/api/v1"
        self.well_known: dict | None = None
        self.writes: list[dict] = []
        self.write_status = 204
        # Ambienti senza ambiente superiore: l'impianto stesso, dove il kit tiene i gruppi.
        self.root_locations: set[str] = set()

    @classmethod
    def with_kit(cls) -> FakeKnxApi:
        api = cls()
        api.add_function("porta", "Porta d'ingresso", ["knx:switching"], room="Ingresso")
        api.add_function(
            "luce-1",
            "Luce soggiorno",
            ["knx:switchLight", "urn:knx:fct.switchLight"],
            room="Soggiorno",
            datapoints=[switch_datapoint("on")],
        )
        api.add_function(
            "luce-2",
            "Luce bagno",
            ["knx:dimming", "urn:knx:fct.dimming"],
            room="Bagno",
            datapoints=[switch_datapoint("off")],
        )
        api.add_function(
            "luce-3",
            "Luce camera",
            ["urn:knx.mft.produttore.uscita"],
            room="Camera da letto",
            trade="tag:lighting",
            datapoints=[switch_datapoint("false")],
        )
        api.add_function("termostato", "Termostato", [], room=None)
        return api

    def add_function(
        self,
        function_id: str,
        title: str,
        types: list[str],
        *,
        room: str | None,
        datapoints: list[dict] | None = None,
        trade: str | None = None,
        at_root: bool = False,
    ) -> None:
        item = _item(function_id, "function", title)
        item["meta"] = {"@type": types}
        if trade:
            item["attributes"]["tag:operatesForTrade"] = trade
        self.functions[function_id] = item
        self.locations[function_id] = _item(f"loc-{room}", "location", room) if room else None
        if room and at_root:
            self.root_locations.add(f"loc-{room}")
        self.datapoints[function_id] = [
            {"id": f"{function_id}-dp{index}", **dp} for index, dp in enumerate(datapoints or [])
        ]

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "PUT":
            return self._write(request)
        if request.method == "POST" and request.url.path.endswith("/logout"):
            self.logout_requests.append(_form(request))
            return httpx2.Response(self.logout_status)
        if request.method == "POST":
            return self._token(request)
        self.requests.append(request)
        if request.url.path == "/.well-known/knx":
            return self._well_known(request)
        if not request.url.path.startswith(self.base_path):
            return _error(404, "Not Found")
        path = request.url.path.removeprefix(self.base_path)
        if path in self.raw_bodies:
            return httpx2.Response(200, content=self.raw_bodies[path])
        if self._bearer(request) not in self.valid_tokens:
            return _error(401, "Unauthorized")
        if path in self.statuses:
            return _error(self.statuses[path], "Errore")
        return self._route(path, request)

    def _route(self, path: str, request: httpx2.Request) -> httpx2.Response:
        parts = [unquote(part) for part in path.strip("/").split("/")]
        match parts:
            case ["installations"]:
                return _collection(self.installations, request)
            case ["sites"]:
                return _collection(self.sites, request)
            case ["functions"]:
                return _collection(list(self.functions.values()), request)
            case ["functions", function_id] if function_id in self.functions:
                return _single(self.functions[function_id])
            case ["functions", function_id, "location"] if function_id in self.functions:
                return _single(self.locations[function_id])
            case ["functions", function_id, "datapoints"] if function_id in self.functions:
                return _collection(self.datapoints[function_id], request)
            case ["locations", location_id, "parentlocation"] if (
                location_id in self._location_ids()
            ):
                if location_id in self.root_locations:
                    return _single(None)
                return _single(_item("loc-impianto", "location", "Impianto"))
        return _error(404, "Not Found")

    def _location_ids(self) -> set[str]:
        return {location["id"] for location in self.locations.values() if location}

    def _write(self, request: httpx2.Request) -> httpx2.Response:
        """Scrive i valori come updateDatapoints: dopo il comando l'impianto aggiorna lo stato."""
        self.requests.append(request)
        if request.url.path != f"{self.base_path}/datapoints/values":
            return _error(404, "Not Found")
        if self._bearer(request) not in self.valid_tokens:
            return _error(401, "Unauthorized")
        body = json.loads(request.content)
        self.writes.append(body)
        if self.write_status >= 300:
            return _error(self.write_status, "Errore")
        for item in body["data"]:
            assert item["type"] == "datapoint"
            assert isinstance(item["attributes"]["value"], str)
            for datapoints in self.datapoints.values():
                if any(dp["id"] == item["id"] for dp in datapoints):
                    for dp in datapoints:
                        if dp["attributes"].get("readable") is not False:
                            dp["attributes"]["value"] = item["attributes"]["value"]
        return httpx2.Response(self.write_status)

    def _well_known(self, request: httpx2.Request) -> httpx2.Response:
        if self._bearer(request) not in self.valid_tokens:
            return _error(401, "Unauthorized")
        if self.well_known is None:
            return _error(404, "Not Found")
        return httpx2.Response(200, json=self.well_known)

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        form = _form(request)
        self.token_requests.append(form)
        if self.token_status != 200:
            return httpx2.Response(self.token_status, json={"error": self.token_error})
        if form["grant_type"] == "authorization_code" and form.get("code") not in self.auth_codes:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        self.issued += 1
        token = f"token-{self.issued}"
        self.valid_tokens = {token}
        payload = self.token_payload or {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": 1440,
            "refresh_token": f"refresh-{self.issued}",
        }
        return httpx2.Response(200, json=payload)

    @staticmethod
    def _bearer(request: httpx2.Request) -> str:
        return request.headers.get("Authorization", "").removeprefix("Bearer ")


def _form(request: httpx2.Request) -> dict[str, Any]:
    """Campi del corpo form; le credenziali Basic finiscono nel campo `basic`."""
    form: dict[str, Any] = {
        key: values[0] for key, values in parse_qs(request.content.decode()).items()
    }
    header = request.headers.get("Authorization", "")
    if header.startswith("Basic "):
        form["basic"] = base64.b64decode(header.removeprefix("Basic ")).decode()
    return form


def _item(item_id: str, item_type: str, title: str) -> dict:
    return {"id": item_id, "type": item_type, "attributes": {"title": title}}


def _json(status: int, body: Any) -> httpx2.Response:
    return httpx2.Response(
        status, content=json.dumps(body).encode(), headers={"Content-Type": MEDIA_TYPE}
    )


def _single(item: dict | None) -> httpx2.Response:
    return _json(200, {"data": item})


def _collection(items: list[dict], request: httpx2.Request) -> httpx2.Response:
    number = int(request.url.params.get("page[number]", "0"))
    size = int(request.url.params.get("page[size]", "65536"))
    page = items[number * size : (number + 1) * size]
    meta = {"collection": {"number": number, "size": len(page), "total": len(items)}}
    return _json(200, {"meta": meta, "data": page})


def _error(status: int, title: str) -> httpx2.Response:
    errors = [{"title": title, "status": str(status), "detail": "dettaglio del server"}]
    return _json(status, {"errors": errors})
