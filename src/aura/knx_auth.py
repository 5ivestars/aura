"""Token di accesso OAuth2 per le KNX IoT 3rd Party API.

Secondo la specifica pubblica (v2.1.0) le risorse si leggono con un token Bearer,
rilasciato dall'endpoint dei token (`/oauth/access`, relativo all'URL base, se il
servizio non ne indica un altro) con i grant `client_credentials`, `authorization_code`
e `refresh_token`; il client si autentica con HTTP Basic. Quando il servizio chiede il
login dell'utente (AURA_KNX_AUTHORIZE_URL), il primo token si ottiene con il comando
`aura-knx-login` (modulo knx_login) e il refresh token si conserva in AURA_KNX_TOKEN_FILE.
Con AURA_KNX_GRANT=client_credentials, invece, il token si chiede solo con client id e
secret, senza utente né refresh token.
"""

import asyncio
import logging
import re
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx2

from aura.config import KnxSettings
from aura.errors import AccessDeniedError, GatewayError
from aura.token_store import TokenStore

__all__ = ["OAuth2Token", "StaticToken", "TokenProvider", "create_token_provider"]

_logger = logging.getLogger(__name__)

# Il token si rinnova un minuto prima della scadenza dichiarata dal server.
_REFRESH_MARGIN_SECONDS = 60.0

# Codici di errore standard di OAuth2 (RFC 6749, 5.2) e cosa controllare.
_LOGIN_HINT = "eseguire il login dell'utente con aura-knx-login"
_OAUTH_ERROR_HINTS = {
    "invalid_client": (
        "client id o secret non riconosciuti; se sono giusti, provare l'altro valore di "
        "AURA_KNX_CLIENT_AUTH (basic o post)"
    ),
    "unauthorized_client": (
        "il client non può usare questo tipo di accesso: serve il login dell'utente "
        "(AURA_KNX_AUTHORIZE_URL e aura-knx-login)"
    ),
    "unsupported_grant_type": (
        "il servizio non accetta l'accesso con le sole credenziali del client: serve il login "
        "dell'utente (AURA_KNX_AUTHORIZE_URL e aura-knx-login)"
    ),
    "invalid_scope": "scope non valido: controllare AURA_KNX_SCOPE",
    "invalid_grant": f"sessione scaduta o refresh token non valido: {_LOGIN_HINT}",
    "invalid_request": "richiesta non accettata: controllare AURA_KNX_TOKEN_URL e il metodo",
}
# Per lo scambio del codice di login lo stesso errore ha un significato diverso.
_LOGIN_ERROR_HINTS = {
    "invalid_grant": (
        "codice scaduto o già usato, oppure AURA_KNX_REDIRECT_URI diverso da quello "
        "registrato: ripetere il login, incollando l'indirizzo subito"
    ),
}
# Con le sole credenziali del client alcuni errori vogliono dire altro.
_USER_LOGIN_ALTERNATIVE = (
    "oppure usare il login dell'utente (AURA_KNX_GRANT=authorization_code e aura-knx-login)"
)
_CLIENT_CREDENTIALS_HINTS = {
    "unauthorized_client": (
        "il client non è abilitato all'accesso con le sole credenziali del client (con Keycloak: "
        "opzione Service accounts del client): chiedere al fornitore del servizio di abilitarlo, "
        f"{_USER_LOGIN_ALTERNATIVE}"
    ),
    "unsupported_grant_type": (
        "il servizio non accetta l'accesso con le sole credenziali del client: chiedere al "
        f"fornitore del servizio di abilitarlo, {_USER_LOGIN_ALTERNATIVE}"
    ),
    "invalid_scope": (
        "scope non valido: controllare AURA_KNX_SCOPE (con le sole credenziali del client gli "
        "scope del login dell'utente, come offline_access, di solito non servono)"
    ),
}
_LOGIN_REQUIRED = f"Serve il login dell'utente sul servizio KNX IoT: {_LOGIN_HINT}."
# Campi della risposta del token che si possono mostrare (niente token).
_PUBLIC_TOKEN_FIELDS = ("token_type", "expires_in", "refresh_expires_in", "scope")


class TokenProvider(Protocol):
    """Fornisce il token Bearer da mettere nelle richieste."""

    async def get_token(self) -> str:
        """Restituisce un token valido, chiedendone uno nuovo se serve."""
        ...

    def invalidate(self) -> bool:
        """Scarta il token attuale; restituisce True se se ne può ottenere uno nuovo."""
        ...


class StaticToken:
    """Token fisso preso da AURA_KNX_ACCESS_TOKEN: quando scade va sostituito a mano."""

    def __init__(self, token: str) -> None:
        self._token = token

    async def get_token(self) -> str:
        return self._token

    def invalidate(self) -> bool:
        return False


class OAuth2Token:
    """Token ottenuto e rinnovato dall'endpoint dei token.

    Con un refresh token (da AURA_KNX_TOKEN_FILE, scritto da aura-knx-login, oppure da
    AURA_KNX_REFRESH_TOKEN) usa il grant `refresh_token`. Senza, usa `client_credentials`,
    salvo quando il servizio chiede il login dell'utente: allora chiede di eseguirlo.
    Il refresh token nuovo restituito a ogni rinnovo si salva subito nel file.

    Con AURA_KNX_GRANT=client_credentials usa solo client id e secret: ignora token fissi,
    refresh token e file dei token, e chiede un token nuovo quando quello attuale scade o
    viene rifiutato.
    """

    def __init__(
        self,
        settings: KnxSettings,
        http: httpx2.AsyncClient,
        clock: Callable[[], float] = time.monotonic,
        *,
        store: TokenStore | None = None,
    ) -> None:
        self._settings = settings
        self._http = http
        self._clock = clock
        self._client_only = settings.client_credentials_only
        self._store = store
        self._token = "" if self._client_only else settings.access_token
        self._expires_at: float | None = None
        self._refresh_token = "" if self._client_only else settings.refresh_token
        self._last_stored = ""
        self._lock = asyncio.Lock()
        self._info: dict[str, Any] = {}

    @property
    def token_info(self) -> dict[str, Any]:
        """Campi pubblici dell'ultima risposta dell'endpoint dei token (niente token)."""
        return dict(self._info)

    async def get_token(self) -> str:
        async with self._lock:
            if not self._token or self._is_expired():
                await self._renew()
            return self._token

    def invalidate(self) -> bool:
        self._token = ""
        return True

    async def login_with_code(self, code: str, code_verifier: str = "") -> dict[str, Any]:
        """Scambia il codice del login con i token e salva il refresh token.

        Restituisce solo i campi pubblici della risposta (tipo e durata, niente token).
        Solleva OSError se il refresh token non si può salvare.
        """
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._settings.redirect_uri,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        async with self._lock:
            payload = await self._post_token(data)
            refresh_token = payload.get("refresh_token")
            if not isinstance(refresh_token, str) or not refresh_token:
                raise GatewayError(
                    "Il servizio non ha restituito un refresh token: AURA non può mantenere "
                    "l'accesso. Controllare gli scope richiesti (AURA_KNX_SCOPE)."
                )
            self._accept(payload, data["grant_type"], strict=True)
        return {key: payload[key] for key in _PUBLIC_TOKEN_FIELDS if key in payload}

    async def logout(self) -> int | None:
        """Chiude la sessione sul servizio (se c'è AURA_KNX_LOGOUT_URL) e cancella i token.

        Restituisce lo stato HTTP della risposta al logout, oppure None se il servizio
        non è stato contattato.
        """
        if self._client_only and self._store is not None:
            # Sessione di un login dell'utente fatto prima di passare a client_credentials.
            refresh_token = self._store.load()
        else:
            refresh_token = self._current_refresh_token()
        status = None
        if refresh_token and self._settings.logout_url:
            data, auth = self._client_auth({"refresh_token": refresh_token})
            try:
                response = await self._http.post(self._settings.logout_url, data=data, auth=auth)
                status = response.status_code
            except httpx2.RequestError as error:
                _logger.warning("Logout sul servizio non riuscito: %r", error)
        self._token = ""
        self._discard_refresh_token()
        return status

    def _is_expired(self) -> bool:
        return self._expires_at is not None and self._clock() >= self._expires_at

    def _current_refresh_token(self) -> str:
        """Refresh token da usare; uno nuovo nel file (dopo un login) vince su quello in memoria."""
        if self._client_only:
            return ""
        if self._store is not None:
            stored = self._store.load()
            if stored and stored != self._last_stored:
                self._last_stored = stored
                self._refresh_token = stored
        return self._refresh_token

    async def _renew(self) -> None:
        refresh_token = self._current_refresh_token()
        if refresh_token:
            data = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        elif self._settings.user_login:
            raise AccessDeniedError(_LOGIN_REQUIRED)
        else:
            data = {"grant_type": "client_credentials", "scope": self._settings.scope}
        payload = await self._post_token(data)
        self._accept(payload, data["grant_type"])

    def _client_auth(self, data: dict[str, str]) -> tuple[dict[str, str], httpx2.BasicAuth | None]:
        """Aggiunge l'autenticazione del client: HTTP Basic oppure campi nel corpo."""
        settings = self._settings
        if settings.client_secret and settings.client_auth == "basic":
            return data, httpx2.BasicAuth(settings.client_id, settings.client_secret)
        data = {**data, "client_id": settings.client_id}
        if settings.client_secret:
            data["client_secret"] = settings.client_secret
        return data, None

    async def _post_token(self, data: dict[str, str]) -> dict[str, Any]:
        """Chiede un token all'endpoint dei token e restituisce la risposta già controllata."""
        grant_type = data["grant_type"]
        body, auth = self._client_auth(data)
        try:
            response = await self._http.post(
                self._settings.resolved_token_url,
                data=body,
                auth=auth,
                headers={"Accept": "application/json"},
            )
        except httpx2.TimeoutException as error:
            raise GatewayError("Il servizio di autenticazione non risponde (timeout).") from error
        except httpx2.RequestError as error:
            _logger.warning("Richiesta del token non riuscita: %r", error)
            raise GatewayError("Impossibile raggiungere il servizio di autenticazione.") from error

        if response.status_code in (400, 401, 403):
            code, message = _rejection(response, grant_type)
            if code == "invalid_grant" and grant_type == "refresh_token":
                self._discard_refresh_token()
            raise AccessDeniedError(message)
        if response.status_code != 200:
            status = response.status_code
            raise GatewayError(
                f"Il servizio di autenticazione ha risposto con l'errore HTTP {status}."
            )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise GatewayError("Il servizio di autenticazione non ha restituito un token valido.")
        return payload

    def _accept(self, payload: dict[str, Any], grant_type: str, *, strict: bool = False) -> None:
        """Tiene il token nuovo, calcola la scadenza e salva l'eventuale refresh token."""
        self._token = payload["access_token"]
        self._info = {key: payload[key] for key in _PUBLIC_TOKEN_FIELDS if key in payload}
        expires_in = payload.get("expires_in")
        if isinstance(expires_in, int | float) and not isinstance(expires_in, bool):
            self._expires_at = self._clock() + max(expires_in - _REFRESH_MARGIN_SECONDS, 0.0)
        else:
            self._expires_at = None
        new_refresh = payload.get("refresh_token")
        # Con le sole credenziali del client un eventuale refresh token non serve: si ignora.
        if isinstance(new_refresh, str) and new_refresh and not self._client_only:
            self._save_refresh_token(new_refresh, strict=strict)
        _logger.info("Nuovo token di accesso KNX ottenuto (grant %s).", grant_type)

    def _save_refresh_token(self, refresh_token: str, *, strict: bool) -> None:
        self._refresh_token = refresh_token
        if self._store is None:
            return
        try:
            self._store.save(refresh_token)
        except OSError as error:
            if strict:
                raise
            _logger.warning(
                "Refresh token non salvato in %s (%s): resta solo in memoria.",
                self._store.path,
                type(error).__name__,
            )
            return
        self._last_stored = refresh_token

    def _discard_refresh_token(self) -> None:
        """Scarta il refresh token non più valido, anche dal file."""
        self._refresh_token = ""
        if self._store is None:
            return
        try:
            self._store.clear()
        except OSError as error:
            _logger.warning(
                "File dei token %s non cancellato (%s).", self._store.path, type(error).__name__
            )
            # Il token rimasto nel file non è più buono: si riprende solo un login nuovo.
            self._last_stored = self._store.load()


def _rejection(response: httpx2.Response, grant_type: str) -> tuple[str | None, str]:
    """Codice OAuth2 (se c'è) e messaggio per un token rifiutato."""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    code = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(code, str) or not re.fullmatch(r"[a-z_]{1,40}", code):
        code = None
    _logger.warning(
        "Richiesta del token rifiutata (HTTP %d, grant %s, errore OAuth2 %s).",
        response.status_code,
        grant_type,
        code or "non indicato",
    )
    hints = _OAUTH_ERROR_HINTS
    if grant_type == "authorization_code":
        hints = {**_OAUTH_ERROR_HINTS, **_LOGIN_ERROR_HINTS}
    elif grant_type == "client_credentials":
        hints = {**_OAUTH_ERROR_HINTS, **_CLIENT_CREDENTIALS_HINTS}
    hint = hints.get(code or "", "controllare le credenziali KNX in config.env")
    if code:
        return code, f"Autenticazione rifiutata ({code}): {hint}."
    return None, f"Autenticazione rifiutata: {hint}."


def create_token_provider(settings: KnxSettings, http: httpx2.AsyncClient) -> TokenProvider:
    """Con un client OAuth2 configurato i token si rinnovano da soli, altrimenti token fisso.

    Con le sole credenziali del client il file dei token non serve e non si apre.
    """
    if settings.client_id:
        use_file = settings.token_file and not settings.client_credentials_only
        store = TokenStore(settings.token_file) if use_file else None
        return OAuth2Token(settings, http, store=store)
    return StaticToken(settings.access_token)
