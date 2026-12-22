"""Test del client MCP da riga di comando (aura-client)."""

import json

import pytest

from aura import client

pytestmark = pytest.mark.anyio


async def test_lists_tools(server, capsys):
    assert await client.run(["tools"], transport=server) == 0
    output = capsys.readouterr().out
    assert "list_installations:" in output
    assert "get_light_state:" in output


async def test_calls_tool_with_arguments(server, capsys):
    argv = [
        "call",
        "get_light_state",
        "--arg",
        "installation_id=kit-demo",
        "--arg",
        "light_id=luce-1",
    ]
    assert await client.run(argv, transport=server) == 0
    assert json.loads(capsys.readouterr().out)["is_on"] is True


async def test_reports_tool_errors(server, capsys):
    argv = ["call", "list_lights", "--arg", "installation_id=altro"]
    assert await client.run(argv, transport=server) == 1
    assert "non esiste" in capsys.readouterr().err


async def test_list_arguments_are_json(server, capsys):
    argv = [
        "call",
        "set_lights_state",
        "--arg",
        "installation_id=kit-demo",
        "--arg",
        'light_ids=["luce-2","luce-3"]',
        "--arg",
        "on=true",
    ]
    assert await client.run(argv, transport=server) == 1
    error = capsys.readouterr().err
    assert "Luce bagno (Bagno); Luce camera (Camera da letto)" in error
    assert "confirmation_code=" in error


def test_other_values_stay_text():
    assert client._parse_tool_args(["light_id=123", "on=false"]) == {
        "light_id": "123",
        "on": "false",
    }


async def test_rejects_malformed_list(server):
    with pytest.raises(SystemExit, match="Elenco non valido per 'light_ids'"):
        await client.run(["call", "set_lights_state", "--arg", "light_ids=[luce"], transport=server)


async def test_rejects_malformed_arguments(server):
    with pytest.raises(SystemExit, match="NOME=VALORE"):
        await client.run(["call", "list_lights", "--arg", "senza-uguale"], transport=server)


def test_main_runs_the_command(monkeypatch):
    async def fake_run():
        return 0

    monkeypatch.setattr(client, "run", fake_run)
    with pytest.raises(SystemExit) as exit_info:
        client.main()
    assert exit_info.value.code == 0
