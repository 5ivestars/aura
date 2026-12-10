"""Collegamento dei componenti: sceglie l'implementazione dell'impianto dalla configurazione."""

import logging

from aura.config import Settings
from aura.fake_gateway import FakeGateway
from aura.gateway import InstallationGateway
from aura.knx_gateway import KnxIotGateway

__all__ = ["configure_logging", "create_gateway"]


def create_gateway(settings: Settings) -> InstallationGateway:
    """Restituisce l'implementazione indicata da `AURA_BACKEND`."""
    if settings.backend == "knx":
        return KnxIotGateway(settings)
    return FakeGateway.with_demo_data()


def configure_logging(level: str) -> None:
    """Log sul terminale al livello indicato da AURA_LOG_LEVEL."""
    logging.basicConfig(level=level)
    if level != "DEBUG":
        # Il client HTTP scrive ogni richiesta con l'indirizzo completo: solo in DEBUG.
        logging.getLogger("httpx2").setLevel(logging.WARNING)
