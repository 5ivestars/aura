"""Test dei messaggi dei comandi da riga di comando (modulo terminal)."""

import logging

from aura import terminal


def test_messages_go_to_stdout_and_errors_to_stderr(capsys):
    terminal.say("Accesso riuscito.")
    terminal.error("Login non riuscito.")
    captured = capsys.readouterr()
    assert captured.out == "Accesso riuscito.\n"
    assert captured.err == "Login non riuscito.\n"


def test_messages_ignore_the_server_log_level(capsys, caplog):
    caplog.set_level(logging.ERROR)  # come con AURA_LOG_LEVEL=ERROR; ripristinato dopo il test
    terminal.say("Impianti: 1")
    assert capsys.readouterr().out == "Impianti: 1\n"


def test_messages_do_not_reach_the_server_log(capsys):
    terminal.say("solo sul terminale")
    assert capsys.readouterr().out == "solo sul terminale\n"
    assert logging.getLogger("aura.terminal").propagate is False


def test_logger_is_configured_once(capsys):
    terminal.say("uno")
    terminal.say("due")
    assert capsys.readouterr().out == "uno\ndue\n"
    handlers = logging.getLogger("aura.terminal").handlers
    assert sum(type(handler).__name__ == "_TerminalHandler" for handler in handlers) == 1
