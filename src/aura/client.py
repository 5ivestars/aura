"""Client MCP minimo da riga di comando, per provare il server senza un servizio AI.

Esempi:
    aura-client tools
    aura-client call list_installations
    aura-client call get_light_state --arg installation_id=kit-demo --arg light_id=luce-1
    aura-client call set_lights_state --arg installation_id=kit-demo \
        --arg 'light_ids=["luce-1","luce-2"]' --arg on=false
"""

import argparse
import asyncio
import json
from typing import Any

from fastmcp import Client

from aura import terminal

__all__ = ["main", "run"]

_DEFAULT_URL = "http://127.0.0.1:8000/mcp"


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="aura-client", description="Client MCP di AURA.")
    parser.add_argument("--url", default=_DEFAULT_URL, help=f"URL del server MCP ({_DEFAULT_URL}).")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tools", help="Elenca gli strumenti esposti dal server.")
    call = commands.add_parser("call", help="Chiama uno strumento.")
    call.add_argument("tool", help="Nome dello strumento.")
    call.add_argument(
        "--arg",
        action="append",
        default=[],
        metavar="NOME=VALORE",
        help="Argomento dello strumento; si può ripetere. Un elenco si scrive in JSON.",
    )
    return parser.parse_args(argv)


def _parse_tool_args(pairs: list[str]) -> dict[str, Any]:
    arguments: dict[str, Any] = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or not name:
            raise SystemExit(f"Argomento non valido: '{pair}'. Usare NOME=VALORE.")
        arguments[name] = _parse_value(name, value)
    return arguments


def _parse_value(name: str, value: str) -> Any:
    """Gli elenchi si scrivono in JSON; gli altri valori restano testo (anche gli id numerici)."""
    if not value.startswith("["):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        raise SystemExit(
            f'Elenco non valido per \'{name}\': usare JSON, per esempio ["a","b"].'
        ) from None


async def run(argv: list[str] | None = None, transport: Any = None) -> int:
    """Esegue il comando; `transport` permette ai test di passare il server in memoria."""
    args = _parse_args(argv)
    async with Client(transport or args.url) as client:
        if args.command == "tools":
            for tool in await client.list_tools():
                terminal.say(f"{tool.name}: {tool.description}")
            return 0
        result = await client.call_tool(args.tool, _parse_tool_args(args.arg), raise_on_error=False)
        if result.is_error:
            message = " ".join(getattr(item, "text", "") for item in result.content)
            terminal.error(f"Errore: {message}")
            return 1
        terminal.say(json.dumps(result.structured_content, ensure_ascii=False, indent=2))
        return 0


def main() -> None:
    """Punto di ingresso di `aura-client`."""
    raise SystemExit(asyncio.run(run()))
