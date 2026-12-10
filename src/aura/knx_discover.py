"""Diagnosi dell'URL base del servizio KNX IoT: comando `aura-knx-discover`.

Con la sessione di AURA (login dell'utente o credenziali del client) il comando:

1. legge `/.well-known/knx` alla radice dell'host, dove il servizio indica la versione delle
   API, la base degli indirizzi (che può contenere anche l'impianto dell'utente, per esempio
   `/api/v2/plants/<id>`, o variabili da sostituire) e i collegamenti disponibili;
2. prova le risorse principali sulla base configurata in AURA_KNX_BASE_URL e, se diversa,
   su quella indicata dal servizio, scrivendo solo lo stato HTTP e il numero di elementi.

Gli id sono nascosti con `<id>` e i valori delle variabili non si mostrano, così il
riepilogo si può riferire senza dati dell'impianto. Solo l'ultima riga, quella da copiare
in config.env, contiene l'indirizzo vero ed è segnata come tale.
"""

import argparse
import asyncio
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit

import httpx2

from aura import terminal
from aura.config import Settings
from aura.errors import AccessDeniedError, GatewayError
from aura.knx_client import WELL_KNOWN_PATH, KnxApiClient
from aura.knx_login import knx_settings_or_exit

__all__ = ["discover_main", "expand", "mask", "run_discover"]

# Risorse provate su ogni base, nell'ordine in cui AURA le usa.
_RESOURCES = ("/node", "/installations", "/sites", "/locations", "/devices", "/functions")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_VARIABLE = re.compile(r"\{([^{}]+)\}")


def mask(path: str) -> str:
    """Percorso con gli id sostituiti da `<id>` (UUID e segmenti con cifre lunghi 6 o più)."""
    path = _UUID.sub("<id>", path)
    return "/".join("<id>" if _looks_like_id(part) else part for part in path.split("/"))


def expand(base: str, templates: Any) -> str | None:
    """Base con ogni variabile sostituita dal primo valore indicato; None se ne manca uno."""
    missing = False

    def first_value(match: re.Match[str]) -> str:
        nonlocal missing
        spec = templates.get(match.group(1)) if isinstance(templates, dict) else None
        values = spec.get("values") if isinstance(spec, dict) else None
        if not isinstance(values, list) or not values or not isinstance(values[0], str):
            missing = True
            return match.group(0)
        return quote(values[0], safe="")

    expanded = _VARIABLE.sub(first_value, base)
    return None if missing else expanded


def run_discover(
    settings: Settings,
    *,
    write: Callable[[str], None] = terminal.say,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> int:
    """Esegue la diagnosi; 0 se una base permette di leggere gli impianti, altrimenti 1."""
    return asyncio.run(_discover(settings, write, transport))


async def _discover(
    settings: Settings, write: Callable[[str], None], transport: httpx2.AsyncBaseTransport | None
) -> int:
    client = KnxApiClient(settings.knx, transport=transport)
    try:
        write(
            "Diagnosi del servizio KNX IoT. Gli id sono nascosti con <id>: questo riepilogo si "
            "può riferire, tranne l'eventuale riga finale segnata."
        )
        write("")
        write(f"{WELL_KNOWN_PATH}:")
        try:
            document = await client.get_well_known()
        except GatewayError as error:
            write(f"  {error}")
            discovered = None
        else:
            discovered = _describe(document, write)

        configured = urlsplit(settings.knx.base_url).path.rstrip("/")
        write("")
        write(f"Base configurata (AURA_KNX_BASE_URL): {mask(configured) or '/'}")
        if await _probe_all(client, f"{client.origin}{configured}", write):
            write("")
            write("Esito: la base configurata permette di leggere gli impianti.")
            return 0

        if discovered is not None and discovered.rstrip("/") != configured:
            write("")
            write(f"Base indicata dal servizio: {mask(discovered)}")
            if await _probe_all(client, f"{client.origin}{discovered}", write):
                write("")
                write(
                    "Esito: la base indicata dal servizio funziona. Mettere in config.env questa "
                    "riga (contiene l'indirizzo vero: NON incollarla in chat):"
                )
                write(f"AURA_KNX_BASE_URL={client.origin}{discovered.rstrip('/')}")
                return 0
        write("")
        write(
            "Esito: nessuna base permette di leggere impianti (/installations o /sites). "
            "Riferire questo riepilogo e controllare l'URL base nella documentazione del servizio."
        )
        return 1
    except GatewayError as error:
        write(f"Diagnosi non riuscita: {error}")
        return 1
    finally:
        await client.aclose()


def _describe(document: dict[str, Any], write: Callable[[str], None]) -> str | None:
    """Scrive cosa dice /.well-known/knx e restituisce la base da provare (o None)."""
    api = document.get("api")
    api = api if isinstance(api, dict) else {}
    version = api.get("version")
    write(f"  versione delle API: {version if isinstance(version, str) else 'non indicata'}")
    for item in _objects(document.get("supportedversions")):
        base = item.get("base")
        write(f"  versione supportata: {item.get('version')} ({mask(str(base))})")
    for item in _objects(document.get("links")):
        rel = item.get("rel")
        suffix = f" (rel {rel})" if isinstance(rel, str) else ""
        write(f"  collegamento: {mask(str(item.get('href')))}{suffix}")

    base = api.get("base")
    if not isinstance(base, str) or not base.strip("/"):
        write("  base: non indicata")
        return None
    write(f"  base: {mask(base)}")
    if not base.startswith("/"):
        write("  (la base non comincia con /: AURA la aggiunge)")
    # La specifica vuole la base con la / iniziale e senza quella finale.
    base = f"/{base.strip('/')}"
    templates = api.get("templates")
    for name in _VARIABLE.findall(base):
        spec = templates.get(name) if isinstance(templates, dict) else None
        values = spec.get("values") if isinstance(spec, dict) else None
        count = len(values) if isinstance(values, list) else 0
        write(f"  variabile {{{name}}}: {count} valori")
    expanded = expand(base, templates)
    if expanded is None:
        write("  la base ha variabili senza valori: AURA non la può completare da sola")
        return None
    if expanded != base:
        write(f"  base con il primo valore di ogni variabile: {mask(expanded)}")
    return expanded


async def _probe_all(client: KnxApiClient, base_url: str, write: Callable[[str], None]) -> bool:
    """Prova le risorse principali; True se /installations o /sites restituiscono elementi."""
    readable = False
    for resource in _RESOURCES:
        try:
            status, count = await client.probe(f"{base_url.rstrip('/')}{resource}")
        except AccessDeniedError:
            raise
        except GatewayError as error:
            write(f"  {resource}: {error}")
            continue
        line = f"  {resource}: HTTP {status}"
        if count is not None:
            line += f", {count} {'elemento' if count == 1 else 'elementi'}"
        write(line)
        if resource in ("/installations", "/sites") and 200 <= status < 300 and count:
            readable = True
    return readable


def _looks_like_id(segment: str) -> bool:
    if not segment or segment.startswith("{") or segment == "<id>":
        return False
    return len(segment) >= 6 and any(char.isdigit() for char in segment)


def _objects(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def discover_main(argv: list[str] | None = None) -> None:
    """Comando `aura-knx-discover`."""
    argparse.ArgumentParser(
        prog="aura-knx-discover",
        description=(
            "Diagnosi dell'URL base del servizio KNX IoT: legge /.well-known/knx e prova le "
            "risorse principali, senza mostrare dati dell'impianto."
        ),
    ).parse_args(argv)
    raise SystemExit(run_discover(knx_settings_or_exit()))
