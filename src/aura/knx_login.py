"""Comandi `aura-knx-login` e `aura-knx-logout` per l'accesso OAuth2 alle KNX IoT API.

Con `authorization_code` gestisce login nel browser (PKCE S256, redirect locale o `--incolla`),
salva il refresh token in `AURA_KNX_TOKEN_FILE` e verifica l'accesso; con `client_credentials`
verifica direttamente token e impianti. Nessuna credenziale o token viene mostrato a schermo.
"""

import argparse
import asyncio
import base64
import contextlib
import hashlib
import re
import secrets
import webbrowser
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2

from aura import terminal
from aura.bootstrap import configure_logging
from aura.config import Settings
from aura.domain import AccessStatus
from aura.errors import ConfigError, GatewayError
from aura.http_trace import trace_hooks
from aura.knx_auth import OAuth2Token
from aura.knx_client import KnxApiClient
from aura.knx_gateway import KnxIotGateway
from aura.login_receiver import LOCAL_REDIRECT_HOSTS, RedirectReceiver, is_local_redirect
from aura.token_store import TokenStore

__all__ = [
    "LoginError",
    "authorization_url",
    "code_from_redirect",
    "knx_settings_or_exit",
    "login_main",
    "logout_main",
    "pkce_pair",
    "run_login",
    "run_logout",
]

# Quanto aspetta il comando il ritorno del browser, quando lo riceve da solo.
_LOGIN_WAIT_SECONDS = 300.0
# Da questa durata in su la sessione si descrive in giorni, senza consigli sugli scope.
_LONG_SESSION_SECONDS = 7 * 86_400

# Errori standard che il servizio può mettere nell'indirizzo di ritorno (RFC 6749, 4.1.2.1).
_REDIRECT_ERROR_HINTS = {
    "access_denied": "login annullato o accesso negato all'utente",
    "invalid_scope": "scope non valido: controllare AURA_KNX_SCOPE",
    "unauthorized_client": "il client non può usare il login dell'utente",
    "unsupported_response_type": "il servizio non accetta response_type=code",
    "invalid_request": "richiesta non valida: controllare AURA_KNX_CLIENT_ID e AURA_KNX_SCOPE",
    "login_required": "serve il login: ripetere aprendo il link nel browser",
}


class LoginError(Exception):
    """Il login non si può completare; il messaggio dice cosa fare."""


def pkce_pair() -> tuple[str, str]:
    """Coppia PKCE (RFC 7636): verifier casuale e challenge S256."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorization_url(settings: Settings, state: str, code_challenge: str) -> str:
    """Link della pagina di login del servizio."""
    knx = settings.knx
    params = {
        "response_type": "code",
        "client_id": knx.client_id,
        "redirect_uri": knx.redirect_uri,
        "scope": knx.scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    separator = "&" if urlsplit(knx.authorize_url).query else "?"
    return f"{knx.authorize_url}{separator}{urlencode(params)}"


def code_from_redirect(redirected: str, state: str) -> str:
    """Estrae il codice dall'indirizzo di ritorno, dopo aver controllato `state`."""
    parts = urlsplit(redirected.strip())
    params = parse_qs(parts.query)
    fragment = parse_qs(parts.fragment)
    if (
        "code" not in params
        and "error" not in params
        and ("code" in fragment or "error" in fragment)
    ):
        params = fragment
    error = _first(params, "error")
    if error:
        code = error if re.fullmatch(r"[a-z_]{1,40}", error) else ""
        hint = _REDIRECT_ERROR_HINTS.get(code, "vedere il messaggio nella pagina del servizio")
        raise LoginError(f"il servizio ha risposto {code or 'con un errore'} ({hint}).")
    if _first(params, "state") != state:
        raise LoginError(
            "lo state non corrisponde: ripetere il login usando l'ultimo link stampato."
        )
    code = _first(params, "code")
    if not code:
        raise LoginError(
            "nell'indirizzo manca il parametro code: copiare l'indirizzo completo dalla barra "
            "del browser."
        )
    return code


def run_login(
    settings: Settings,
    *,
    read: Callable[[str], str] = input,
    write: Callable[[str], None] = terminal.say,
    transport: httpx2.AsyncBaseTransport | None = None,
    paste: bool = False,
    open_browser: Callable[[str], object] = webbrowser.open,
    wait_seconds: float = _LOGIN_WAIT_SECONDS,
) -> int:
    """Esegue il login; restituisce il codice di uscita del comando.

    Se l'indirizzo di ritorno è http://localhost:PORTA/..., il comando riceve il ritorno da
    solo (niente da copiare); altrimenti, o con `paste`, si incolla l'indirizzo a mano.
    """
    knx = settings.knx
    if not knx.user_login:
        if knx.client_id and knx.client_secret:
            return _check_client_access(settings, write=write, transport=transport)
        write(
            f"Con questa configurazione ({knx.access_mode}) non c'è un login da fare. Per il "
            "login dell'utente servono AURA_KNX_GRANT=authorization_code e "
            "AURA_KNX_AUTHORIZE_URL in config.env (vedi config.env.example)."
        )
        return 2
    if not knx.token_file:
        write(
            "Serve AURA_KNX_TOKEN_FILE, il file dove salvare il refresh token "
            "(con docker compose è già impostato)."
        )
        return 2

    state = secrets.token_urlsafe(16)
    verifier, challenge = pkce_pair()
    link = authorization_url(settings, state, challenge)
    if not paste and is_local_redirect(knx.redirect_uri):
        result = asyncio.run(
            _receive_login(
                settings,
                state,
                verifier,
                link,
                write=write,
                open_browser=open_browser,
                transport=transport,
                wait_seconds=wait_seconds,
            )
        )
        if result is not None:
            return result

    write("1. Apri questo link nel browser e accedi con l'utente del servizio:")
    write("")
    write(link)
    write("")
    write(
        "2. Dopo il login il browser va alla pagina di ritorno (può anche mostrare un errore "
        "o restare bianca). Copia l'indirizzo completo dalla barra e incollalo qui subito: "
        "il codice scade in pochi minuti."
    )
    try:
        code = code_from_redirect(read("Indirizzo della pagina di ritorno: "), state)
        info, check = asyncio.run(_complete_login(settings, code, verifier, transport))
    except (LoginError, GatewayError) as error:
        write(f"Login non riuscito: {error}")
        return 1
    except OSError as error:
        write(_store_error(settings, error))
        return 1
    _report_success(write, settings, info, check)
    return 0


async def _receive_login(
    settings: Settings,
    state: str,
    verifier: str,
    link: str,
    *,
    write: Callable[[str], None],
    open_browser: Callable[[str], object],
    transport: httpx2.AsyncBaseTransport | None,
    wait_seconds: float,
) -> int | None:
    """Login senza copia e incolla: AURA riceve da sola l'indirizzo di ritorno.

    Restituisce il codice di uscita, oppure None se la porta dell'indirizzo di ritorno
    non è libera: in quel caso si passa al copia e incolla.
    """
    knx = settings.knx
    receiver = RedirectReceiver(knx.redirect_uri, settings.host)
    try:
        await receiver.start()
    except OSError as error:
        write(
            f"La porta {receiver.port} dell'indirizzo di ritorno non è libera "
            f"({type(error).__name__}). Sul Mac la usa spesso il Ricevitore AirPlay: si spegne "
            "in Impostazioni di Sistema > Generali > AirDrop e Handoff. Per questa volta si "
            "usa il copia e incolla."
        )
        return None
    try:
        write("1. Apri questo link nel browser e accedi con l'utente del servizio:")
        write("")
        write(link)
        write("")
        with contextlib.suppress(Exception):
            open_browser(link)
        minutes = max(int(wait_seconds // 60), 1)
        write(
            f"2. Dopo il login il browser torna su {knx.redirect_uri} e AURA riceve il codice "
            f"da sola: non serve copiare niente. Aspetto al massimo {minutes} minuti "
            "(Ctrl+C per annullare)."
        )
        if settings.host not in LOCAL_REDIRECT_HOSTS:
            write(
                f"   Con Docker la porta va pubblicata: docker compose run --rm "
                f"-p 127.0.0.1:{receiver.port}:{receiver.port} aura aura-knx-login"
            )
        try:
            redirected = await receiver.wait(wait_seconds)
        except TimeoutError:
            write(
                f"Login non riuscito: in {minutes} minuti il browser non è tornato su "
                f"{knx.redirect_uri}. Ripetere aura-knx-login; con Docker controllare l'opzione "
                "-p, oppure usare aura-knx-login --incolla."
            )
            return 1
        try:
            code = code_from_redirect(redirected, state)
            info, check = await _complete_login(settings, code, verifier, transport)
        except (LoginError, GatewayError) as error:
            receiver.finish(False, f"Login non riuscito: {error}")
            write(f"Login non riuscito: {error}")
            return 1
        except OSError as error:
            message = _store_error(settings, error)
            receiver.finish(False, message)
            write(message)
            return 1
        receiver.finish(True, f"Login riuscito. {check} Puoi chiudere questa pagina.")
        _report_success(write, settings, info, check)
        return 0
    finally:
        await receiver.stop()


def _report_success(
    write: Callable[[str], None], settings: Settings, info: dict[str, Any], check: str
) -> None:
    write(f"Login riuscito. Refresh token salvato in {settings.knx.token_file}.")
    write(_session_note(info))
    write(f"Prova di lettura: {check}")


def _store_error(settings: Settings, error: OSError) -> str:
    return (
        f"Login riuscito, ma il refresh token non si può salvare in {settings.knx.token_file} "
        f"({type(error).__name__}): controllare AURA_KNX_TOKEN_FILE."
    )


def _check_client_access(
    settings: Settings,
    *,
    write: Callable[[str], None],
    transport: httpx2.AsyncBaseTransport | None,
) -> int:
    """Accesso con le credenziali del client: niente login, si prova solo che funzioni."""
    write(
        f"Accesso con {settings.knx.access_mode}: AURA chiede il token da sola con client id "
        "e secret, senza login dell'utente e senza link da aprire."
    )
    try:
        info, status = asyncio.run(_client_access(settings, transport))
    except GatewayError as error:
        write(f"Accesso non riuscito: {error}")
        return 1
    write(f"Token ottenuto{_validity(info)}. Il server ne chiede uno nuovo da solo quando scade.")
    write(f"Prova di lettura: {status.detail}")
    return 0 if status.connected else 1


def run_logout(
    settings: Settings,
    *,
    write: Callable[[str], None] = terminal.say,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> int:
    """Chiude la sessione salvata; restituisce il codice di uscita del comando."""
    knx = settings.knx
    if not knx.token_file or not TokenStore(knx.token_file).load():
        write("Nessuna sessione salvata: niente da chiudere.")
        return 0
    status = asyncio.run(_logout(settings, transport))
    if not knx.logout_url:
        write("Token cancellato da questo computer (AURA_KNX_LOGOUT_URL non impostato).")
    elif status is None:
        write(
            "Token cancellato da questo computer, ma il servizio non ha risposto: la sessione "
            "scadrà da sola."
        )
    elif 200 <= status < 300:
        write("Sessione chiusa sul servizio e token cancellato da questo computer.")
    else:
        write(
            f"Il servizio ha risposto HTTP {status} al logout; il token è stato comunque "
            "cancellato da questo computer."
        )
    return 0


async def _complete_login(
    settings: Settings, code: str, verifier: str, transport: httpx2.AsyncBaseTransport | None
) -> tuple[dict[str, Any], str]:
    knx = settings.knx
    async with _http(settings, transport) as http:
        tokens = OAuth2Token(knx, http, store=TokenStore(knx.token_file))
        info = await tokens.login_with_code(code, verifier)
        client = KnxApiClient(knx, transport=transport, tokens=tokens)
        try:
            status = await KnxIotGateway(settings, client=client).check_access()
        finally:
            await client.aclose()
    return info, status.detail


async def _client_access(
    settings: Settings, transport: httpx2.AsyncBaseTransport | None
) -> tuple[dict[str, Any], AccessStatus]:
    knx = settings.knx
    async with _http(settings, transport) as http:
        tokens = OAuth2Token(knx, http)
        await tokens.get_token()
        client = KnxApiClient(knx, transport=transport, tokens=tokens)
        try:
            status = await KnxIotGateway(settings, client=client).check_access()
        finally:
            await client.aclose()
    return tokens.token_info, status


async def _logout(settings: Settings, transport: httpx2.AsyncBaseTransport | None) -> int | None:
    knx = settings.knx
    async with _http(settings, transport) as http:
        return await OAuth2Token(knx, http, store=TokenStore(knx.token_file)).logout()


def _http(settings: Settings, transport: httpx2.AsyncBaseTransport | None) -> httpx2.AsyncClient:
    knx = settings.knx
    return httpx2.AsyncClient(
        timeout=knx.timeout,
        transport=transport,
        event_hooks=trace_hooks() if knx.http_trace else None,
    )


def _session_note(info: dict[str, Any]) -> str:
    """Quanto dura la sessione, secondo la risposta del servizio."""
    seconds = info.get("refresh_expires_in")
    if not isinstance(seconds, int) or isinstance(seconds, bool):
        return "Il server rinnova il token da solo finché il servizio lo accetta."
    if seconds == 0:
        return "Sessione senza scadenza per inattività (offline): il server la rinnova da solo."
    if seconds >= _LONG_SESSION_SECONDS:
        days = seconds // 86_400
        return (
            f"La sessione dura circa {days} giorni anche senza uso: il server la rinnova da solo."
        )
    minutes = max(seconds // 60, 1)
    return (
        f"La sessione scade se il server non la usa per circa {minutes} minuti: in quel caso "
        "serve un nuovo login. Se la documentazione prevede lo scope offline_access, "
        "aggiungerlo ad AURA_KNX_SCOPE per una sessione più lunga."
    )


def _validity(info: dict[str, Any]) -> str:
    """Durata del token, secondo la risposta del servizio (testo vuoto se non la dice)."""
    seconds = info.get("expires_in")
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds <= 0:
        return ""
    return f", valido circa {max(seconds // 60, 1)} minuti"


def _first(params: dict[str, list[str]], name: str) -> str:
    values = params.get(name)
    return values[0] if values else ""


def knx_settings_or_exit() -> Settings:
    """Configurazione per i comandi del servizio KNX IoT; esce con un messaggio se non va."""
    try:
        settings = Settings.from_env()
    except ConfigError as error:
        raise SystemExit(f"Configurazione non valida: {error}") from None
    if settings.backend != "knx":
        raise SystemExit("Questo comando serve solo con AURA_BACKEND=knx.")
    configure_logging(settings.log_level)
    return settings


def login_main(argv: list[str] | None = None) -> None:
    """Comando `aura-knx-login`."""
    parser = argparse.ArgumentParser(
        prog="aura-knx-login",
        description=(
            "Login dell'utente sul servizio KNX IoT (OAuth2 authorization code); con "
            "AURA_KNX_GRANT=client_credentials prova l'accesso con client id e secret."
        ),
    )
    parser.add_argument(
        "--incolla",
        action="store_true",
        help=(
            "non ricevere da solo il ritorno del browser: incollare a mano l'indirizzo della "
            "pagina di ritorno"
        ),
    )
    args = parser.parse_args(argv)
    raise SystemExit(run_login(knx_settings_or_exit(), paste=args.incolla))


def logout_main(argv: list[str] | None = None) -> None:
    """Comando `aura-knx-logout`."""
    argparse.ArgumentParser(
        prog="aura-knx-logout",
        description="Chiude la sessione salvata da aura-knx-login e cancella il token.",
    ).parse_args(argv)
    raise SystemExit(run_logout(knx_settings_or_exit()))
