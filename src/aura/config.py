"""Configurazione letta dalle variabili d'ambiente (vedi config.env.example)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

from aura.errors import ConfigError

__all__ = ["DEFAULT_GROUP_TYPES", "DEFAULT_LIGHT_TYPES", "DEFAULT_SCOPE", "KnxSettings", "Settings"]

_BACKENDS = ("fake", "knx")
_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

# Host per cui si accetta http invece di https: solo prove in locale, per esempio con un mock.
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "host.docker.internal")

DEFAULT_LIGHT_TYPES = ("light", "lighting", "dimming")
DEFAULT_GROUP_TYPES = ("group", "gruppo")
# Scope della specifica pubblica: read per leggere, write per i comandi.
DEFAULT_SCOPE = "read write"
_CLIENT_AUTH_METHODS = ("basic", "post")
_TRUE_VALUES = ("true", "1", "yes", "si", "sì", "on")
_FALSE_VALUES = ("false", "0", "no", "off", "")


@dataclass(frozen=True)
class KnxSettings:
    """Accesso alle KNX IoT 3rd Party API.

    I valori reali stanno solo in config.env. I segreti sono esclusi da `repr`,
    così non finiscono nei log.
    """

    base_url: str = ""
    token_url: str = ""
    authorize_url: str = ""
    redirect_uri: str = ""
    logout_url: str = ""
    token_file: str = ""
    access_token: str = field(default="", repr=False)
    client_id: str = ""
    client_secret: str = field(default="", repr=False)
    refresh_token: str = field(default="", repr=False)
    scope: str = DEFAULT_SCOPE
    client_auth: str = "basic"
    timeout: float = 10.0
    light_types: tuple[str, ...] = DEFAULT_LIGHT_TYPES
    group_types: tuple[str, ...] = DEFAULT_GROUP_TYPES
    http_trace: bool = False

    @property
    def user_login(self) -> bool:
        """True se l'accesso usa il login dell'utente (OAuth2 authorization code con PKCE)."""
        return bool(self.authorize_url)

    @property
    def access_mode(self) -> str:
        """Descrizione del modo di accesso, per i log e i messaggi (senza valori)."""
        if self.user_login:
            return "login dell'utente (authorization_code)"
        if self.client_id:
            return "refresh token dell'utente (AURA_KNX_REFRESH_TOKEN)"
        return "token fisso (AURA_KNX_ACCESS_TOKEN)"

    @property
    def resolved_token_url(self) -> str:
        """Endpoint dei token: quello indicato, altrimenti `/oauth/access` sotto l'URL base."""
        return self.token_url or f"{self.base_url.rstrip('/')}/oauth/access"


@dataclass(frozen=True)
class Settings:
    """Parametri di avvio del server MCP."""

    backend: str = "fake"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    knx: KnxSettings = field(default_factory=KnxSettings)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Legge la configurazione; le variabili mancanti prendono il valore predefinito."""
        env = os.environ if env is None else env

        backend = env.get("AURA_BACKEND", cls.backend).strip().lower()
        if backend not in _BACKENDS:
            raise ConfigError(f"AURA_BACKEND deve valere {' o '.join(_BACKENDS)}, non '{backend}'.")

        log_level = env.get("AURA_LOG_LEVEL", cls.log_level).strip().upper()
        if log_level not in _LOG_LEVELS:
            raise ConfigError(f"AURA_LOG_LEVEL deve essere uno tra {', '.join(_LOG_LEVELS)}.")

        raw_port = env.get("AURA_PORT", str(cls.port)).strip()
        try:
            port = int(raw_port)
        except ValueError:
            raise ConfigError(f"AURA_PORT deve essere un numero, non '{raw_port}'.") from None
        if not 1 <= port <= 65535:
            raise ConfigError(f"AURA_PORT deve essere tra 1 e 65535, non {port}.")

        host = env.get("AURA_HOST", cls.host).strip() or cls.host
        knx = _knx_from_env(env) if backend == "knx" else KnxSettings()
        return cls(backend=backend, host=host, port=port, log_level=log_level, knx=knx)


def _knx_from_env(env: Mapping[str, str]) -> KnxSettings:
    """Legge e controlla le variabili AURA_KNX_*, richieste solo con AURA_BACKEND=knx.

    I controlli seguono l'ordine delle variabili in config.env.example: indirizzi,
    modo di accesso, poi le opzioni.
    """
    access = KnxSettings(
        base_url=_base_url(env),
        token_url=_optional_url(env, "AURA_KNX_TOKEN_URL"),
        logout_url=_optional_url(env, "AURA_KNX_LOGOUT_URL"),
        access_token=_value(env, "AURA_KNX_ACCESS_TOKEN"),
        client_id=_value(env, "AURA_KNX_CLIENT_ID"),
        client_secret=_value(env, "AURA_KNX_CLIENT_SECRET"),
        refresh_token=_value(env, "AURA_KNX_REFRESH_TOKEN"),
        authorize_url=_value(env, "AURA_KNX_AUTHORIZE_URL"),
        redirect_uri=_value(env, "AURA_KNX_REDIRECT_URI"),
    )
    _check_access(access)
    token_file = _value(env, "AURA_KNX_TOKEN_FILE")
    return replace(
        access,
        token_file=os.path.expanduser(token_file) if token_file else "",
        scope=_value(env, "AURA_KNX_SCOPE") or DEFAULT_SCOPE,
        client_auth=_client_auth(env),
        timeout=_timeout(env),
        light_types=_terms(env, "AURA_KNX_LIGHT_TYPES", DEFAULT_LIGHT_TYPES),
        group_types=_terms(env, "AURA_KNX_GROUP_TYPES", DEFAULT_GROUP_TYPES),
        http_trace=_http_trace(env),
    )


def _value(env: Mapping[str, str], name: str) -> str:
    return env.get(name, "").strip()


def _base_url(env: Mapping[str, str]) -> str:
    base_url = _value(env, "AURA_KNX_BASE_URL").rstrip("/")
    if not base_url:
        raise ConfigError("Con AURA_BACKEND=knx serve AURA_KNX_BASE_URL.")
    _check_url("AURA_KNX_BASE_URL", base_url)
    return base_url


def _optional_url(env: Mapping[str, str], name: str) -> str:
    url = _value(env, name)
    if url:
        _check_url(name, url)
    return url


def _check_access(knx: KnxSettings) -> None:
    """Controlla che le variabili bastino per il modo di accesso scelto.

    Con un client OAuth2 l'accesso è sempre dell'utente: con il login (authorization code)
    oppure con un suo refresh token. Le sole credenziali del client non bastano, perché il
    servizio reale non le accetta (verbale esterno del 2026-12-09).
    """
    if knx.user_login:
        _check_login(knx.authorize_url, knx.redirect_uri, knx.token_url, knx.client_id)
    elif knx.client_id and not knx.refresh_token:
        raise ConfigError(
            "Con AURA_KNX_CLIENT_ID serve il login dell'utente (AURA_KNX_AUTHORIZE_URL, "
            "AURA_KNX_TOKEN_URL e AURA_KNX_REDIRECT_URI, poi aura-knx-login) oppure "
            "AURA_KNX_REFRESH_TOKEN."
        )
    elif not knx.client_id and not knx.access_token:
        raise ConfigError(
            "Con AURA_BACKEND=knx serve il login dell'utente (AURA_KNX_CLIENT_ID e "
            "AURA_KNX_AUTHORIZE_URL) oppure AURA_KNX_ACCESS_TOKEN."
        )


def _client_auth(env: Mapping[str, str]) -> str:
    client_auth = (_value(env, "AURA_KNX_CLIENT_AUTH") or "basic").lower()
    if client_auth not in _CLIENT_AUTH_METHODS:
        raise ConfigError("AURA_KNX_CLIENT_AUTH deve valere basic o post.")
    return client_auth


def _timeout(env: Mapping[str, str]) -> float:
    raw_timeout = _value(env, "AURA_KNX_TIMEOUT") or "10"
    try:
        timeout = float(raw_timeout)
    except ValueError:
        raise ConfigError(f"AURA_KNX_TIMEOUT deve essere un numero, non '{raw_timeout}'.") from None
    if not 0 < timeout <= 120:
        raise ConfigError("AURA_KNX_TIMEOUT deve essere tra 0 e 120 secondi.")
    return timeout


def _terms(env: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Elenco di termini separati da virgole, in minuscolo; se è vuoto vale il predefinito."""
    terms = tuple(t.strip().lower() for t in _value(env, name).split(",") if t.strip())
    return terms or default


def _http_trace(env: Mapping[str, str]) -> bool:
    raw_trace = _value(env, "AURA_KNX_HTTP_TRACE").lower()
    if raw_trace not in _TRUE_VALUES + _FALSE_VALUES:
        raise ConfigError("AURA_KNX_HTTP_TRACE deve valere true o false.")
    return raw_trace in _TRUE_VALUES


def _check_login(authorize_url: str, redirect_uri: str, token_url: str, client_id: str) -> None:
    """Controlli per il login dell'utente (OAuth2 authorization code)."""
    missing = [
        name
        for name, present in (
            ("AURA_KNX_AUTHORIZE_URL", authorize_url),
            ("AURA_KNX_TOKEN_URL", token_url),
            ("AURA_KNX_CLIENT_ID", client_id),
            ("AURA_KNX_REDIRECT_URI", redirect_uri),
        )
        if not present
    ]
    if missing:
        raise ConfigError(f"Per il login dell'utente servono anche {', '.join(missing)}.")
    _check_url("AURA_KNX_AUTHORIZE_URL", authorize_url)
    parts = urlsplit(redirect_uri)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ConfigError(
            "AURA_KNX_REDIRECT_URI deve essere un URL completo, uguale a quello registrato "
            "per il client."
        )


def _check_url(name: str, url: str) -> None:
    """Accetta https; http solo verso la macchina locale (mock per le prove)."""
    parts = urlsplit(url)
    if not parts.netloc:
        raise ConfigError(f"{name} deve essere un URL completo, per esempio https://host/percorso.")
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS:
        return
    raise ConfigError(f"{name} deve usare https (http è ammesso solo verso localhost).")
