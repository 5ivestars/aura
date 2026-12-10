"""Messaggi dei comandi da riga di comando (aura-client, aura-knx-login, aura-knx-discover).

Le norme di codifica escludono print dal codice del prodotto (T201): anche i messaggi
per chi usa i comandi passano dal log. Il logger «aura.terminal» scrive solo il testo
del messaggio, sull'uscita standard (`say`) o sull'uscita degli errori (`error`),
qualunque sia il livello scelto con AURA_LOG_LEVEL.
"""

import logging
import sys

__all__ = ["error", "say"]

_LOGGER_NAME = "aura.terminal"


class _TerminalHandler(logging.Handler):
    """Scrive il solo testo del messaggio; da WARNING in su sull'uscita degli errori."""

    def emit(self, record: logging.LogRecord) -> None:
        # L'uscita si sceglie a ogni messaggio, non una volta per tutte: così vale anche
        # quando l'uscita standard viene sostituita, per esempio dai test.
        stream = sys.stderr if record.levelno >= logging.WARNING else sys.stdout
        stream.write(f"{self.format(record)}\n")
        stream.flush()


def _terminal_logger() -> logging.Logger:
    """Restituisce il logger dei comandi, configurato al primo uso e non all'importazione."""
    logger = logging.getLogger(_LOGGER_NAME)
    if not any(isinstance(handler, _TerminalHandler) for handler in logger.handlers):
        logger.addHandler(_TerminalHandler())
        logger.setLevel(logging.INFO)
        # Senza propagazione il messaggio non compare una seconda volta nel log del server.
        logger.propagate = False
    return logger


def say(message: str) -> None:
    """Scrive un messaggio per chi usa il comando."""
    _terminal_logger().info(message)


def error(message: str) -> None:
    """Scrive un messaggio di errore per chi usa il comando."""
    _terminal_logger().error(message)
