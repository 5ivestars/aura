"""Traccia completa degli scambi HTTP con il servizio KNX IoT, per il debug.

Si attiva con AURA_KNX_HTTP_TRACE=true. Per ogni risposta scrive nel log del server la
richiesta (metodo, URL, header, corpo) e la risposta (stato, header, corpo), compresi
gli scambi con l'endpoint dei token. I segreti (header Authorization e dei cookie,
client id e secret, token) sono sostituiti dalla loro lunghezza; se un valore ha spazi
o virgolette ai bordi, la traccia lo segnala. Il resto compare per intero: indirizzi e
dati del servizio restano nel log, che va letto sul proprio computer e non condiviso.
"""

import base64
import binascii
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any
from urllib.parse import parse_qsl

import httpx2

__all__ = ["EventHook", "format_exchange", "mask", "trace_hooks"]

_logger = logging.getLogger(__name__)

# Oltre questa lunghezza il corpo si tronca, per non riempire il log con le collezioni grandi.
_MAX_BODY_CHARS = 100_000

_SECRET_HEADERS = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
)
# Campi segreti nel corpo o nella query di una richiesta e nel corpo di una risposta.
_REQUEST_SECRETS = frozenset(
    {
        "client_id",
        "client_secret",
        "refresh_token",
        "access_token",
        "code",
        "code_verifier",
        "password",
        "assertion",
        "client_assertion",
    }
)
_RESPONSE_SECRETS = frozenset({"access_token", "refresh_token", "id_token", "client_secret"})

type EventHook = Callable[[httpx2.Response], Awaitable[None]]


def trace_hooks() -> dict[str, list[EventHook]]:
    """Event hook del client HTTP che scrivono ogni scambio nel log."""
    return {"response": [_log_exchange]}


async def _log_exchange(response: httpx2.Response) -> None:
    try:
        await response.aread()
        _logger.info("%s", format_exchange(response))
    except Exception:  # la traccia non deve mai interrompere una richiesta
        _logger.exception("Traccia HTTP non riuscita.")


def format_exchange(response: httpx2.Response) -> str:
    """Testo della traccia di uno scambio: prima la richiesta, poi la risposta."""
    request = response.request
    lines = [
        "Traccia HTTP (AURA_KNX_HTTP_TRACE):",
        f">>> {request.method} {_format_url(request.url)}",
        *_format_headers(request.headers.multi_items()),
    ]
    request_body = _request_body(request)
    if request_body is not None:
        lines += [">>> corpo:", *_indent(request_body)]

    status = f"{response.http_version} {response.status_code} {response.reason_phrase}".strip()
    lines += [f"<<< {status}{_elapsed(response)}", *_format_headers(response.headers.multi_items())]
    content = response.content
    if content:
        body = _format_body(content, response.headers.get("content-type", ""), _RESPONSE_SECRETS)
        lines += [f"<<< corpo ({len(content)} byte):", *_indent(body)]
    else:
        lines.append("<<< corpo vuoto")
    return "\n".join(lines)


def mask(value: Any) -> str:
    """Nasconde un segreto mostrando solo la lunghezza e i problemi ai bordi."""
    if not isinstance(value, str):
        return "<nascosto>"
    return f"<nascosto: {_describe(value)}>"


def _describe(value: str) -> str:
    text = f"{len(value)} caratteri"
    if value != value.strip() or value[:1] in ('"', "'") or value[-1:] in ('"', "'"):
        text += ", attenzione: spazi o virgolette ai bordi"
    return text


def _format_url(url: httpx2.URL) -> str:
    address, _, query = str(url).partition("?")
    pairs = parse_qsl(query, keep_blank_values=True)
    if not any(key.lower() in _REQUEST_SECRETS for key, _ in pairs):
        return str(url)
    shown = "&".join(
        f"{key}={mask(value) if key.lower() in _REQUEST_SECRETS else value}" for key, value in pairs
    )
    return f"{address}?{shown}"


def _format_headers(items: Iterable[tuple[str, str]]) -> list[str]:
    return [f"    {name}: {_header_value(name, value)}" for name, value in items]


def _header_value(name: str, value: str) -> str:
    if name.lower() not in _SECRET_HEADERS:
        return value
    if name.lower() != "authorization":
        return mask(value)
    scheme, _, credentials = value.partition(" ")
    if scheme.lower() == "basic":
        return f"Basic {_basic_credentials(credentials)}"
    if scheme.lower() == "bearer":
        return f"Bearer {mask(credentials)}"
    return mask(value)


def _basic_credentials(encoded: str) -> str:
    """Descrive le credenziali HTTP Basic (client id e secret) senza mostrarle."""
    try:
        decoded = base64.b64decode(encoded, validate=True).decode()
    except binascii.Error, UnicodeDecodeError:
        return mask(encoded)
    if ":" not in decoded:
        return mask(encoded)
    client_id, _, secret = decoded.partition(":")
    return f"<nascosto: client id {_describe(client_id)}; secret {_describe(secret)}>"


def _request_body(request: httpx2.Request) -> str | None:
    try:
        content = request.content
    except httpx2.RequestNotRead:
        return "(corpo in streaming, non mostrato)"
    if not content:
        return None
    return _format_body(content, request.headers.get("content-type", ""), _REQUEST_SECRETS)


def _format_body(content: bytes, content_type: str, secrets: frozenset[str]) -> str:
    text = content.decode("utf-8", errors="replace")
    media_type = content_type.split(";")[0].strip().lower()
    if media_type == "application/x-www-form-urlencoded":
        pairs = parse_qsl(text, keep_blank_values=True)
        text = "\n".join(
            f"{key}={mask(value) if key.lower() in secrets else value}" for key, value in pairs
        )
    elif text.lstrip()[:1] in ("{", "["):
        text = _format_json(text, secrets)
    if len(text) > _MAX_BODY_CHARS:
        text = f"{text[:_MAX_BODY_CHARS]}\n… troncato: {len(text)} caratteri in tutto"
    return text


def _format_json(text: str, secrets: frozenset[str]) -> str:
    """JSON indentato con i segreti mascherati; se non è JSON valido, il testo com'è."""
    try:
        data = json.loads(text)
    except ValueError:
        # Il corpo sembra JSON ma non lo è: si mostra intero, perché la traccia serve
        # proprio a vedere le risposte inattese del servizio.
        return text
    return json.dumps(_mask_json(data, secrets), indent=2, ensure_ascii=False)


def _mask_json(value: Any, secrets: frozenset[str]) -> Any:
    if isinstance(value, dict):
        return {
            key: mask(item) if str(key).lower() in secrets else _mask_json(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask_json(item, secrets) for item in value]
    return value


def _elapsed(response: httpx2.Response) -> str:
    try:
        seconds = response.elapsed.total_seconds()
    except RuntimeError:
        return ""
    return f" ({seconds:.2f} s)"


def _indent(text: str) -> list[str]:
    return [f"    {line}" for line in text.splitlines()] or ["    "]
