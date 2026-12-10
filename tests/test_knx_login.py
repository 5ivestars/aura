"""Test di aura-knx-login e aura-knx-logout: link di login, PKCE, ritorno e token salvati."""

import base64
import dataclasses
import hashlib
import logging
import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest
from knx_api import BASE_URL, FakeKnxApi

from aura import knx_login
from aura.config import KnxSettings, Settings
from aura.knx_login import (
    LoginError,
    authorization_url,
    code_from_redirect,
    pkce_pair,
    run_login,
    run_logout,
)
from aura.token_store import TokenStore

REDIRECT = "https://app.example.test/callback"
REALM = "https://auth.example.test/realms/prova/protocol/openid-connect"


def login_settings(tmp_path, **changes) -> Settings:
    knx = KnxSettings(
        base_url=BASE_URL,
        authorize_url=f"{REALM}/auth",
        token_url=f"{REALM}/token",
        logout_url=f"{REALM}/logout",
        redirect_uri=REDIRECT,
        client_id="aura",
        client_secret="segreto",
        scope="openid knx",
        token_file=str(tmp_path / "token.json"),
    )
    return Settings(backend="knx", knx=KnxSettings(**{**knx.__dict__, **changes}))


class Terminal:
    """Finge l'utente: legge il link stampato e risponde con l'indirizzo di ritorno."""

    def __init__(self, reply=None) -> None:
        self.lines: list[str] = []
        self.reply = reply or (lambda state: f"{REDIRECT}?state={state}&code=codice-1")

    def write(self, line: str) -> None:
        self.lines.append(line)

    def read(self, prompt: str) -> str:
        link = next(line for line in self.lines if line.startswith("https://"))
        return self.reply(parse_qs(urlsplit(link).query)["state"][0])

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def test_pkce_pair_uses_s256():
    verifier, challenge = pkce_pair()
    digest = hashlib.sha256(verifier.encode()).digest()
    assert challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert 43 <= len(verifier) <= 128


def test_authorization_url(tmp_path):
    url = authorization_url(login_settings(tmp_path), "stato", "sfida")
    assert url.startswith(f"{REALM}/auth?")
    assert parse_qs(urlsplit(url).query) == {
        "response_type": ["code"],
        "client_id": ["aura"],
        "redirect_uri": [REDIRECT],
        "scope": ["openid knx"],
        "state": ["stato"],
        "code_challenge": ["sfida"],
        "code_challenge_method": ["S256"],
    }
    other = login_settings(tmp_path, authorize_url=f"{REALM}/auth?kc_idp_hint=x")
    assert authorization_url(other, "s", "c").startswith(f"{REALM}/auth?kc_idp_hint=x&")


@pytest.mark.parametrize(
    "redirected",
    [
        f"  {REDIRECT}?state=s1&session_state=x&code=c1  ",
        f"{REDIRECT}#state=s1&code=c1",
    ],
)
def test_code_from_redirect(redirected):
    assert code_from_redirect(redirected, "s1") == "c1"


@pytest.mark.parametrize(
    ("redirected", "message"),
    [
        (f"{REDIRECT}?error=access_denied&state=s1", "access_denied .*annullato"),
        (f"{REDIRECT}?error=invalid_scope&state=s1", "AURA_KNX_SCOPE"),
        (f"{REDIRECT}?error=<b>&state=s1", "con un errore .*pagina del servizio"),
        (f"{REDIRECT}?state=altro&code=c1", "state non corrisponde"),
        (f"{REDIRECT}?code=c1", "state non corrisponde"),
        (f"{REDIRECT}?state=s1", "manca il parametro code"),
    ],
)
def test_code_from_redirect_errors(redirected, message):
    with pytest.raises(LoginError, match=message):
        code_from_redirect(redirected, "s1")


def test_login_saves_token_and_reads_installations(tmp_path):
    api = FakeKnxApi()
    api.token_payload = {
        "access_token": "token-1",
        "refresh_token": "refresh-1",
        "expires_in": 300,
        "refresh_expires_in": 1800,
    }
    api.valid_tokens = {"token-1"}
    terminal = Terminal()
    settings = login_settings(tmp_path)
    code = run_login(settings, read=terminal.read, write=terminal.write, transport=api.transport())
    assert code == 0
    assert "Login riuscito" in terminal.text
    assert "circa 30 minuti" in terminal.text
    assert "Prova di lettura: Accesso alle KNX IoT 3rd Party API riuscito: 1 impianto" in (
        terminal.text
    )
    assert TokenStore(settings.knx.token_file).load() == "refresh-1"
    form = api.token_requests[0]
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == "codice-1"
    assert len(form["code_verifier"]) >= 43
    for secret in ("token-1", "refresh-1", "segreto", "codice-1"):
        assert secret not in terminal.text


@pytest.mark.parametrize(
    ("seconds", "message"),
    [
        (0, "senza scadenza"),
        (30, "circa 1 minuti"),
        (None, "finché il servizio lo accetta"),
        (31_536_000, "circa 365 giorni anche senza uso"),
    ],
)
def test_session_note(seconds, message):
    info = {} if seconds is None else {"refresh_expires_in": seconds}
    assert message in knx_login._session_note(info)


def test_login_reports_rejected_code(tmp_path):
    terminal = Terminal(lambda state: f"{REDIRECT}?state={state}&code=scaduto")
    settings = login_settings(tmp_path)
    code = run_login(
        settings, read=terminal.read, write=terminal.write, transport=FakeKnxApi().transport()
    )
    assert code == 1
    assert "Login non riuscito: Autenticazione rifiutata (invalid_grant): codice scaduto" in (
        terminal.text
    )
    assert TokenStore(settings.knx.token_file).load() == ""


def test_login_reports_redirect_errors(tmp_path):
    terminal = Terminal(lambda state: f"{REDIRECT}?error=access_denied&state={state}")
    assert run_login(login_settings(tmp_path), read=terminal.read, write=terminal.write) == 1
    assert "Login non riuscito: il servizio ha risposto access_denied" in terminal.text


def test_login_reports_unwritable_token_file(tmp_path):
    (tmp_path / "file").write_text("")
    terminal = Terminal()
    settings = login_settings(tmp_path, token_file=str(tmp_path / "file" / "token.json"))
    code = run_login(
        settings, read=terminal.read, write=terminal.write, transport=FakeKnxApi().transport()
    )
    assert code == 1
    assert "non si può salvare" in terminal.text


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"authorize_url": "", "client_secret": "", "refresh_token": "r"},
            "(refresh token del client) non c'è un login da fare",
        ),
        (
            {"authorize_url": "", "client_id": "", "client_secret": ""},
            "AURA_KNX_GRANT=authorization_code e AURA_KNX_AUTHORIZE_URL",
        ),
        ({"token_file": ""}, "AURA_KNX_TOKEN_FILE"),
    ],
)
def test_login_needs_configuration(tmp_path, changes, message):
    terminal = Terminal()
    assert run_login(login_settings(tmp_path, **changes), write=terminal.write) == 2
    assert message in terminal.text


def fail_read(prompt: str) -> str:
    raise AssertionError("con le credenziali del client non si incolla niente")


def test_client_credentials_checks_access_without_link(tmp_path):
    api = FakeKnxApi()
    api.token_payload = {"access_token": "token-1", "expires_in": 300, "token_type": "Bearer"}
    api.valid_tokens = {"token-1"}
    terminal = Terminal()
    settings = login_settings(tmp_path, grant="client_credentials")
    code = run_login(settings, read=fail_read, write=terminal.write, transport=api.transport())
    assert code == 0
    assert "Accesso con credenziali del client (client_credentials)" in terminal.text
    assert "senza link da aprire" in terminal.text
    assert "Token ottenuto, valido circa 5 minuti." in terminal.text
    assert "Prova di lettura: Accesso alle KNX IoT 3rd Party API riuscito: 1 impianto" in (
        terminal.text
    )
    assert "https://" not in terminal.text
    assert api.token_requests == [
        {"grant_type": "client_credentials", "scope": "openid knx", "basic": "aura:segreto"}
    ]
    assert not (tmp_path / "token.json").exists()
    for secret in ("token-1", "segreto"):
        assert secret not in terminal.text


def test_client_credentials_without_link_also_without_grant(tmp_path):
    api = FakeKnxApi()
    terminal = Terminal()
    settings = login_settings(tmp_path, authorize_url="")
    assert run_login(settings, write=terminal.write, transport=api.transport()) == 0
    assert "Accesso con credenziali del client" in terminal.text
    assert api.token_requests[0]["grant_type"] == "client_credentials"


def test_client_credentials_rejected(tmp_path):
    api = FakeKnxApi()
    api.token_status = 401
    api.token_error = "unauthorized_client"
    terminal = Terminal()
    settings = login_settings(tmp_path, grant="client_credentials")
    assert run_login(settings, write=terminal.write, transport=api.transport()) == 1
    assert (
        "Accesso non riuscito: Autenticazione rifiutata (unauthorized_client): il client non è "
        "abilitato" in terminal.text
    )


def test_client_credentials_token_ok_but_reading_fails(tmp_path):
    api = FakeKnxApi()
    api.token_payload = {"access_token": "token-1"}
    api.valid_tokens = {"token-1"}
    api.statuses["/installations"] = 403
    terminal = Terminal()
    settings = login_settings(tmp_path, grant="client_credentials")
    assert run_login(settings, write=terminal.write, transport=api.transport()) == 1
    assert "Token ottenuto. Il server" in terminal.text
    assert "Prova di lettura: " in terminal.lines[-1]


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (300, ", valido circa 5 minuti"),
        (30, ", valido circa 1 minuti"),
        (0, ""),
        (True, ""),
        (None, ""),
    ],
)
def test_validity(seconds, text):
    info = {} if seconds is None else {"expires_in": seconds}
    assert knx_login._validity(info) == text


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Browser:
    """Finge il browser: dopo il login torna da solo sull'indirizzo di ritorno."""

    def __init__(self, redirect: str, query=None) -> None:
        self.redirect = redirect
        self.query = query or (lambda state: f"state={state}&session_state=x&code=codice-1")
        self.status = 0
        self.page = ""
        self.thread: threading.Thread | None = None

    def open(self, link: str) -> bool:
        state = parse_qs(urlsplit(link).query)["state"][0]
        url = f"{self.redirect}?{self.query(state)}"
        self.thread = threading.Thread(target=self._go, args=(url,))
        self.thread.start()
        return True

    def _go(self, url: str) -> None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=10) as response:
                self.status, self.page = response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            self.status, self.page = error.code, error.read().decode()

    def join(self) -> None:
        assert self.thread is not None
        self.thread.join(10)


def local_login(tmp_path, **changes):
    redirect = f"http://localhost:{free_port()}/redirect"
    return login_settings(tmp_path, redirect_uri=redirect, **changes), redirect


def test_login_receives_the_redirect_without_paste(tmp_path):
    api = FakeKnxApi()
    settings, redirect = local_login(tmp_path)
    browser = Browser(redirect)
    terminal = Terminal()
    code = run_login(
        settings,
        read=fail_read,
        write=terminal.write,
        transport=api.transport(),
        open_browser=browser.open,
        wait_seconds=10,
    )
    browser.join()
    assert code == 0
    assert "non serve copiare niente" in terminal.text
    assert "Login riuscito" in terminal.text
    assert browser.status == 200
    assert "Accesso completato" in browser.page
    assert "1 impianto disponibile" in browser.page
    assert TokenStore(settings.knx.token_file).load() == "refresh-1"
    assert api.token_requests[0]["redirect_uri"] == redirect
    for secret in ("codice-1", "token-1", "refresh-1", "segreto"):
        assert secret not in browser.page
        assert secret not in terminal.text


@pytest.mark.parametrize(
    ("query", "message"),
    [
        (lambda state: f"error=access_denied&state={state}", "access_denied"),
        (lambda state: f"state={state}&code=scaduto", "invalid_grant"),
    ],
)
def test_login_failure_is_shown_in_terminal_and_browser(tmp_path, query, message):
    settings, redirect = local_login(tmp_path)
    browser = Browser(redirect, query)
    terminal = Terminal()
    code = run_login(
        settings,
        write=terminal.write,
        transport=FakeKnxApi().transport(),
        open_browser=browser.open,
        wait_seconds=10,
    )
    browser.join()
    assert code == 1
    assert browser.status == 400
    assert message in browser.page
    assert "Login non riuscito: " in terminal.text


def test_login_reports_unwritable_token_file_in_the_browser(tmp_path):
    (tmp_path / "file").write_text("")
    settings, redirect = local_login(tmp_path, token_file=str(tmp_path / "file" / "t.json"))
    browser = Browser(redirect)
    terminal = Terminal()
    code = run_login(
        settings,
        write=terminal.write,
        transport=FakeKnxApi().transport(),
        open_browser=browser.open,
        wait_seconds=10,
    )
    browser.join()
    assert code == 1
    assert "non si può salvare" in browser.page
    assert "non si può salvare" in terminal.text


def test_busy_port_falls_back_to_paste(tmp_path):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        redirect = f"http://localhost:{busy.getsockname()[1]}/redirect"
        settings = login_settings(tmp_path, redirect_uri=redirect)
        terminal = Terminal(lambda state: f"{redirect}?state={state}&code=codice-1")
        code = run_login(
            settings,
            read=terminal.read,
            write=terminal.write,
            transport=FakeKnxApi().transport(),
            open_browser=lambda link: pytest.fail("il browser non va aperto"),
        )
    assert code == 0
    assert "non è libera" in terminal.text
    assert "AirPlay" in terminal.text
    assert "incollalo qui" in terminal.text


def test_paste_option_skips_the_receiver(tmp_path):
    settings, redirect = local_login(tmp_path)
    terminal = Terminal(lambda state: f"{redirect}?state={state}&code=codice-1")
    code = run_login(
        settings,
        read=terminal.read,
        write=terminal.write,
        transport=FakeKnxApi().transport(),
        paste=True,
    )
    assert code == 0
    assert "incollalo qui" in terminal.text


def test_login_gives_up_when_the_browser_never_comes_back(tmp_path):
    settings, redirect = local_login(tmp_path)
    settings = dataclasses.replace(settings, host="0.0.0.0")

    def broken_browser(link):
        raise RuntimeError("nessun browser")

    terminal = Terminal()
    code = run_login(
        settings,
        write=terminal.write,
        transport=FakeKnxApi().transport(),
        open_browser=broken_browser,
        wait_seconds=0.2,
    )
    port = urlsplit(redirect).port
    assert code == 1
    assert f"-p 127.0.0.1:{port}:{port} aura aura-knx-login" in terminal.text
    assert "il browser non è tornato" in terminal.text
    assert "--incolla" in terminal.text


def test_logout(tmp_path):
    api = FakeKnxApi()
    settings = login_settings(tmp_path)
    store = TokenStore(settings.knx.token_file)
    terminal = Terminal()

    assert run_logout(settings, write=terminal.write, transport=api.transport()) == 0
    assert "Nessuna sessione salvata" in terminal.lines[-1]

    store.save("refresh-0")
    assert run_logout(settings, write=terminal.write, transport=api.transport()) == 0
    assert "Sessione chiusa sul servizio" in terminal.lines[-1]
    assert api.logout_requests[0]["refresh_token"] == "refresh-0"
    assert store.load() == ""

    store.save("refresh-0")
    api.logout_status = 400
    run_logout(settings, write=terminal.write, transport=api.transport())
    assert "HTTP 400" in terminal.lines[-1]

    store.save("refresh-0")
    no_url = login_settings(tmp_path, logout_url="")
    run_logout(no_url, write=terminal.write, transport=api.transport())
    assert "AURA_KNX_LOGOUT_URL non impostato" in terminal.lines[-1]
    assert "refresh-0" not in terminal.text


def test_logout_when_service_is_unreachable(tmp_path, monkeypatch):
    settings = login_settings(tmp_path)
    TokenStore(settings.knx.token_file).save("refresh-0")

    async def no_answer(settings, transport):
        return None

    monkeypatch.setattr(knx_login, "_logout", no_answer)
    terminal = Terminal()
    run_logout(settings, write=terminal.write)
    assert "il servizio non ha risposto" in terminal.lines[-1]


ENV = {
    "AURA_BACKEND": "knx",
    "AURA_KNX_BASE_URL": BASE_URL,
    "AURA_KNX_CLIENT_ID": "aura",
    "AURA_KNX_AUTHORIZE_URL": f"{REALM}/auth",
    "AURA_KNX_TOKEN_URL": f"{REALM}/token",
    "AURA_KNX_REDIRECT_URI": REDIRECT,
}


def test_commands_read_the_environment(monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    seen = []
    monkeypatch.setattr(knx_login, "run_login", lambda settings, **kw: seen.append(settings) or 0)
    monkeypatch.setattr(knx_login, "run_logout", lambda settings: seen.append(settings) or 3)
    with pytest.raises(SystemExit) as login_exit:
        knx_login.login_main([])
    with pytest.raises(SystemExit) as logout_exit:
        knx_login.logout_main([])
    assert (login_exit.value.code, logout_exit.value.code) == (0, 3)
    assert seen[0].knx.user_login
    assert logging.getLogger("httpx2").level == logging.WARNING
    logging.getLogger("httpx2").setLevel(logging.NOTSET)


def test_login_command_with_client_credentials(monkeypatch):
    env = {**ENV, "AURA_KNX_GRANT": "client_credentials", "AURA_KNX_CLIENT_SECRET": "segreto"}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    seen = []
    monkeypatch.setattr(knx_login, "run_login", lambda settings, **kw: seen.append(settings) or 0)
    with pytest.raises(SystemExit):
        knx_login.login_main([])
    assert seen[0].knx.client_credentials_only
    logging.getLogger("httpx2").setLevel(logging.NOTSET)


def test_login_command_paste_option(monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    seen = []
    monkeypatch.setattr(knx_login, "run_login", lambda settings, **kw: seen.append(kw) or 0)
    with pytest.raises(SystemExit):
        knx_login.login_main(["--incolla"])
    with pytest.raises(SystemExit):
        knx_login.login_main([])
    assert seen == [{"paste": True}, {"paste": False}]
    logging.getLogger("httpx2").setLevel(logging.NOTSET)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"AURA_BACKEND": "fake"}, "solo con AURA_BACKEND=knx"),
        ({"AURA_KNX_REDIRECT_URI": ""}, "Configurazione non valida: .*AURA_KNX_REDIRECT_URI"),
    ],
)
def test_commands_stop_on_bad_configuration(monkeypatch, env, message):
    for name, value in {**ENV, **env}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=message):
        knx_login.login_main([])
