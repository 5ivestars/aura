"""Refresh token salvato su file, per non rifare il login a ogni avvio del server.

Il file contiene solo il refresh token e la data di salvataggio, mai le credenziali
dell'utente. Si scrive con permessi 600 e con una sostituzione atomica, così il server
non legge mai un file scritto a metà.
"""

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

__all__ = ["TokenStore"]

_logger = logging.getLogger(__name__)


class TokenStore:
    """File del refresh token (AURA_KNX_TOKEN_FILE)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> str:
        """Restituisce il refresh token salvato, oppure una stringa vuota se non c'è."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ""
        except (OSError, ValueError) as error:
            _logger.warning(
                "File dei token %s non leggibile (%s).", self.path, type(error).__name__
            )
            return ""
        token = data.get("refresh_token") if isinstance(data, dict) else None
        return token if isinstance(token, str) else ""

    def save(self, refresh_token: str) -> None:
        """Salva il refresh token; solleva OSError se il file non si può scrivere."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f"{self.path.name}.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            saved_at = datetime.now(UTC).isoformat(timespec="seconds")
            json.dump({"refresh_token": refresh_token, "saved_at": saved_at}, file)
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.path)

    def clear(self) -> None:
        """Cancella il file, se c'è."""
        self.path.unlink(missing_ok=True)
