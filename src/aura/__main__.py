"""Avvio del server MCP: `aura-server` oppure `python -m aura`."""

import logging

from aura.bootstrap import configure_logging, create_gateway
from aura.config import Settings
from aura.errors import ConfigError
from aura.server import build_server

__all__ = ["main"]


def main() -> None:
    """Legge la configurazione e avvia il server MCP su HTTP."""
    try:
        settings = Settings.from_env()
    except ConfigError as error:
        raise SystemExit(f"Configurazione non valida: {error}") from None
    configure_logging(settings.log_level)
    logger = logging.getLogger(__name__)
    logger.info(
        "Avvio di AURA su %s:%d con backend '%s'", settings.host, settings.port, settings.backend
    )
    if settings.backend == "knx":
        logger.info("Accesso alle KNX IoT 3rd Party API: %s", settings.knx.access_mode)
    server = build_server(create_gateway(settings))
    server.run(transport="http", host=settings.host, port=settings.port, show_banner=False)


if __name__ == "__main__":
    main()
