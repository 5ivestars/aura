"""Test dei token OAuth2 sul finto servizio: token fisso, client_credentials, refresh e login."""

import httpx2
import pytest
from knx_api import BASE_URL, FakeKnxApi

from aura.config import KnxSettings
from aura.errors import AccessDeniedError, GatewayError
from aura.knx_auth import OAuth2Token, StaticToken, create_token_provider
from aura.knx_client import KnxApiClient
from aura.token_store import TokenStore

pytestmark = pytest.mark.anyio

CLIENT = KnxSettings(base_url=BASE_URL, client_id="aura", client_secret="segreto")


def make_client(api: FakeKnxApi, settings: KnxSettings) -> KnxApiClient:
    return KnxApiClient(settings, transport=api.transport())


async def test_static_token_cannot_be_renewed():
    token = StaticToken("fisso")
    assert await token.get_token() == "fisso"
    assert token.invalidate() is False


async def test_provider_depends_on_settings():
    async with httpx2.AsyncClient() as http:
        assert isinstance(create_token_provider(CLIENT, http), OAuth2Token)
        static = KnxSettings(base_url=BASE_URL, access_token="fisso")
        assert isinstance(create_token_provider(static, http), StaticToken)


def test_token_url_defaults_to_oauth_access():
    assert CLIENT.resolved_token_url == f"{BASE_URL}/oauth/access"
    custom = KnxSettings(base_url=BASE_URL, token_url="https://auth.example.test/token")
    assert custom.resolved_token_url == "https://auth.example.test/token"


async def test_client_credentials_with_basic_auth():
    api = FakeKnxApi()
    client = make_client(api, CLIENT)
    await client.get_collection("/installations")
    await client.get_collection("/installations")
    assert api.token_requests == [
        {"grant_type": "client_credentials", "scope": "read", "basic": "aura:segreto"}
    ]
    assert api.requests[0].headers["Authorization"] == "Bearer token-1"


async def test_public_client_with_refresh_token_rotation():
    api = FakeKnxApi()
    settings = KnxSettings(base_url=BASE_URL, client_id="aura", refresh_token="refresh-0")
    client = make_client(api, settings)
    await client.get_collection("/installations")
    api.valid_tokens = set()
    assert await client.get_collection("/installations")
    assert api.token_requests == [
        {"grant_type": "refresh_token", "refresh_token": "refresh-0", "client_id": "aura"},
        {"grant_type": "refresh_token", "refresh_token": "refresh-1", "client_id": "aura"},
    ]


async def test_expired_access_token_is_renewed_on_401():
    api = FakeKnxApi()
    settings = KnxSettings(
        base_url=BASE_URL, access_token="scaduto", client_id="aura", client_secret="segreto"
    )
    client = make_client(api, settings)
    assert await client.get_collection("/installations")
    assert len(api.token_requests) == 1
    assert [r.headers["Authorization"] for r in api.requests] == [
        "Bearer scaduto",
        "Bearer token-1",
    ]


async def test_token_is_renewed_before_expiry():
    api = FakeKnxApi()
    now = [0.0]
    async with httpx2.AsyncClient(transport=api.transport()) as http:
        tokens = OAuth2Token(CLIENT, http, clock=lambda: now[0])
        api.token_payload = {"access_token": "breve", "expires_in": 120}
        assert await tokens.get_token() == "breve"
        now[0] = 59.0
        assert await tokens.get_token() == "breve"
        now[0] = 60.0
        api.token_payload = {"access_token": "nuovo", "expires_in": "?"}
        assert await tokens.get_token() == "nuovo"
        now[0] = 10_000.0
        assert await tokens.get_token() == "nuovo"
    assert len(api.token_requests) == 2


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (
            "invalid_client",
            r"\(invalid_client\): .*altro valore di AURA_KNX_CLIENT_AUTH \(basic o post\)",
        ),
        ("unsupported_grant_type", r"\(unsupported_grant_type\): .*aura-knx-login"),
        ("unauthorized_client", r"\(unauthorized_client\): .*login"),
        ("invalid_scope", r"\(invalid_scope\): .*AURA_KNX_SCOPE"),
        ("nuovo_codice", r"\(nuovo_codice\): controllare le credenziali"),
        ("<script>", r"^Autenticazione rifiutata: controllare le credenziali"),
        (None, r"^Autenticazione rifiutata: controllare le credenziali"),
    ],
)
async def test_token_rejection_explains_oauth_error(code, message, caplog):
    api = FakeKnxApi()
    api.token_status = 400
    api.token_error = code
    with pytest.raises(AccessDeniedError, match=message):
        await make_client(api, CLIENT).get_collection("/installations")
    assert "grant client_credentials" in caplog.text
    assert "segreto" not in caplog.text


async def test_token_rejection_without_json():
    def handler(request):
        return httpx2.Response(401, content=b"<html>no</html>")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        with pytest.raises(AccessDeniedError, match="controllare le credenziali"):
            await OAuth2Token(CLIENT, http).get_token()


async def test_client_credentials_in_body():
    api = FakeKnxApi()
    settings = KnxSettings(
        base_url=BASE_URL, client_id="aura", client_secret="segreto", client_auth="post"
    )
    await make_client(api, settings).get_collection("/installations")
    assert api.token_requests == [
        {
            "grant_type": "client_credentials",
            "scope": "read",
            "client_id": "aura",
            "client_secret": "segreto",
        }
    ]


@pytest.mark.parametrize(
    ("status", "payload", "error", "message"),
    [
        (401, None, AccessDeniedError, "Autenticazione rifiutata"),
        (403, None, AccessDeniedError, "Autenticazione rifiutata"),
        (500, None, GatewayError, "errore HTTP 500"),
        (200, {"token_type": "Bearer"}, GatewayError, "token valido"),
        (200, {"access_token": ""}, GatewayError, "token valido"),
    ],
)
async def test_token_endpoint_errors(status, payload, error, message):
    api = FakeKnxApi()
    api.token_status = status
    api.token_payload = payload
    with pytest.raises(error, match=message):
        await make_client(api, CLIENT).get_collection("/installations")


async def test_token_endpoint_returns_non_json():
    def handler(request):
        return httpx2.Response(200, content=b"<html></html>")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        with pytest.raises(GatewayError, match="token valido"):
            await OAuth2Token(CLIENT, http).get_token()


@pytest.mark.parametrize(
    ("exception", "message"),
    [(httpx2.ReadTimeout, "timeout"), (httpx2.ConnectError, "Impossibile raggiungere")],
)
async def test_token_endpoint_network_errors(exception, message):
    def handler(request):
        raise exception("rete non disponibile", request=request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        with pytest.raises(GatewayError, match=message):
            await OAuth2Token(CLIENT, http).get_token()


LOGIN = KnxSettings(
    base_url=BASE_URL,
    token_url="https://auth.example.test/realms/prova/protocol/openid-connect/token",
    authorize_url="https://auth.example.test/realms/prova/protocol/openid-connect/auth",
    logout_url="https://auth.example.test/realms/prova/protocol/openid-connect/logout",
    redirect_uri="https://app.example.test/callback",
    client_id="aura",
    client_secret="segreto",
    scope="openid knx",
)


def login_tokens(api: FakeKnxApi, store: TokenStore | None, settings: KnxSettings = LOGIN):
    http = httpx2.AsyncClient(transport=api.transport())
    return OAuth2Token(settings, http, store=store)


async def test_user_login_is_required_without_refresh_token():
    api = FakeKnxApi()
    with pytest.raises(AccessDeniedError, match="aura-knx-login"):
        await login_tokens(api, None).get_token()
    assert api.token_requests == []


async def test_login_with_code_saves_refresh_token(tmp_path):
    api = FakeKnxApi()
    api.token_payload = {
        "access_token": "token-1",
        "expires_in": 300,
        "refresh_expires_in": 1800,
        "refresh_token": "refresh-1",
        "token_type": "Bearer",
        "id_token": "id-1",
        "scope": "openid knx",
    }
    store = TokenStore(tmp_path / "token.json")
    tokens = login_tokens(api, store)
    info = await tokens.login_with_code("codice-1", "verifier")
    assert info == {
        "token_type": "Bearer",
        "expires_in": 300,
        "refresh_expires_in": 1800,
        "scope": "openid knx",
    }
    assert api.token_requests == [
        {
            "grant_type": "authorization_code",
            "code": "codice-1",
            "redirect_uri": "https://app.example.test/callback",
            "code_verifier": "verifier",
            "basic": "aura:segreto",
        }
    ]
    assert store.load() == "refresh-1"
    assert await tokens.get_token() == "token-1"


async def test_login_with_expired_code_explains_what_to_do(tmp_path):
    api = FakeKnxApi()
    with pytest.raises(AccessDeniedError, match=r"\(invalid_grant\): codice scaduto"):
        await login_tokens(api, TokenStore(tmp_path / "t.json")).login_with_code("vecchio")


async def test_login_without_refresh_token_is_refused(tmp_path):
    api = FakeKnxApi()
    api.token_payload = {"access_token": "token-1"}
    store = TokenStore(tmp_path / "token.json")
    with pytest.raises(GatewayError, match="refresh token"):
        await login_tokens(api, store).login_with_code("codice-1")
    assert store.load() == ""


async def test_login_fails_if_refresh_token_cannot_be_saved(tmp_path):
    (tmp_path / "file").write_text("")
    api = FakeKnxApi()
    with pytest.raises(OSError):
        await login_tokens(api, TokenStore(tmp_path / "file" / "t.json")).login_with_code(
            "codice-1"
        )


async def test_refresh_token_from_file_is_rotated_and_saved(tmp_path):
    api = FakeKnxApi()
    store = TokenStore(tmp_path / "token.json")
    store.save("refresh-0")
    settings = KnxSettings(**{**LOGIN.__dict__, "refresh_token": "da-config"})
    tokens = login_tokens(api, store, settings)
    assert await tokens.get_token() == "token-1"
    assert api.token_requests[0]["refresh_token"] == "refresh-0"
    assert store.load() == "refresh-1"
    tokens.invalidate()
    assert await tokens.get_token() == "token-2"
    assert api.token_requests[1]["refresh_token"] == "refresh-1"


async def test_running_server_picks_up_a_new_login(tmp_path):
    api = FakeKnxApi()
    store = TokenStore(tmp_path / "token.json")
    tokens = login_tokens(api, store)
    with pytest.raises(AccessDeniedError, match="aura-knx-login"):
        await tokens.get_token()
    store.save("refresh-0")
    assert await tokens.get_token() == "token-1"


async def test_expired_session_is_discarded(tmp_path):
    api = FakeKnxApi()
    store = TokenStore(tmp_path / "token.json")
    store.save("refresh-0")
    api.token_status = 400
    api.token_error = "invalid_grant"
    tokens = login_tokens(api, store)
    with pytest.raises(AccessDeniedError, match=r"\(invalid_grant\): sessione scaduta"):
        await tokens.get_token()
    assert store.load() == ""
    with pytest.raises(AccessDeniedError, match="Serve il login"):
        await tokens.get_token()
    assert len(api.token_requests) == 1


async def test_store_errors_do_not_stop_the_server(tmp_path, monkeypatch, caplog):
    api = FakeKnxApi()
    store = TokenStore(tmp_path / "token.json")
    store.save("refresh-0")
    tokens = login_tokens(api, store)

    def fail(*args):
        raise PermissionError("sola lettura")

    monkeypatch.setattr(store, "save", fail)
    assert await tokens.get_token() == "token-1"
    assert "Refresh token non salvato" in caplog.text
    tokens.invalidate()
    assert await tokens.get_token() == "token-2"
    assert api.token_requests[1]["refresh_token"] == "refresh-1"

    monkeypatch.setattr(store, "clear", fail)
    api.token_status = 400
    api.token_error = "invalid_grant"
    tokens.invalidate()
    with pytest.raises(AccessDeniedError, match="invalid_grant"):
        await tokens.get_token()
    assert "non cancellato (PermissionError)" in caplog.text
    with pytest.raises(AccessDeniedError, match="Serve il login"):
        await tokens.get_token()
    assert "refresh-1" not in caplog.text


async def test_logout_revokes_and_forgets_the_session(tmp_path):
    api = FakeKnxApi()
    store = TokenStore(tmp_path / "token.json")
    store.save("refresh-0")
    assert await login_tokens(api, store).logout() == 204
    assert api.logout_requests == [{"refresh_token": "refresh-0", "basic": "aura:segreto"}]
    assert store.load() == ""


async def test_logout_without_url_or_network(tmp_path):
    store = TokenStore(tmp_path / "token.json")
    store.save("refresh-0")
    settings = KnxSettings(**{**LOGIN.__dict__, "logout_url": ""})
    assert await login_tokens(FakeKnxApi(), store, settings).logout() is None
    assert store.load() == ""

    def offline(request):
        raise httpx2.ConnectError("rete non disponibile", request=request)

    store.save("refresh-0")
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(offline)) as http:
        assert await OAuth2Token(LOGIN, http, store=store).logout() is None
    assert store.load() == ""


def test_provider_uses_token_file(tmp_path):
    settings = KnxSettings(**{**LOGIN.__dict__, "token_file": str(tmp_path / "t.json")})
    provider = create_token_provider(settings, httpx2.AsyncClient())
    assert isinstance(provider, OAuth2Token)
    assert provider._store is not None
    assert provider._store.path == tmp_path / "t.json"


async def test_invalid_refresh_token_from_config_falls_back_to_client_credentials():
    api = FakeKnxApi()
    api.token_status = 400
    api.token_error = "invalid_grant"
    settings = KnxSettings(**{**CLIENT.__dict__, "refresh_token": "scaduto"})
    client = make_client(api, settings)
    with pytest.raises(AccessDeniedError, match="invalid_grant"):
        await client.get_collection("/installations")
    api.token_status = 200
    assert await client.get_collection("/installations")
    assert [form["grant_type"] for form in api.token_requests] == [
        "refresh_token",
        "client_credentials",
    ]


CLIENT_ONLY = KnxSettings(
    **{
        **LOGIN.__dict__,
        "grant": "client_credentials",
        "access_token": "fisso",
        "refresh_token": "da-config",
    }
)


async def test_client_credentials_only_ignores_tokens_and_file(tmp_path):
    api = FakeKnxApi()
    now = [0.0]
    store = TokenStore(tmp_path / "token.json")
    store.save("refresh-0")
    async with httpx2.AsyncClient(transport=api.transport()) as http:
        tokens = OAuth2Token(CLIENT_ONLY, http, clock=lambda: now[0], store=store)
        assert await tokens.get_token() == "token-1"
        assert tokens.token_info == {"token_type": "Bearer", "expires_in": 1440}
        now[0] = 1440.0
        assert await tokens.get_token() == "token-2"
        tokens.invalidate()
        assert await tokens.get_token() == "token-3"
    assert [form["grant_type"] for form in api.token_requests] == ["client_credentials"] * 3
    assert api.token_requests[0] == {
        "grant_type": "client_credentials",
        "scope": "openid knx",
        "basic": "aura:segreto",
    }
    # Il refresh token restituito dal servizio si ignora e il file resta com'era.
    assert store.load() == "refresh-0"


def test_client_credentials_only_does_not_open_the_token_file(tmp_path):
    settings = KnxSettings(**{**CLIENT_ONLY.__dict__, "token_file": str(tmp_path / "t.json")})
    provider = create_token_provider(settings, httpx2.AsyncClient())
    assert isinstance(provider, OAuth2Token)
    assert provider._store is None


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("unauthorized_client", r"\(unauthorized_client\): .*Service accounts.*authorization_code"),
        ("unsupported_grant_type", r"\(unsupported_grant_type\): .*AURA_KNX_GRANT"),
        ("invalid_scope", r"\(invalid_scope\): .*offline_access"),
        (
            "invalid_client",
            r"\(invalid_client\): .*altro valore di AURA_KNX_CLIENT_AUTH \(basic o post\)",
        ),
    ],
)
async def test_client_credentials_rejection_explains_what_to_do(code, message):
    api = FakeKnxApi()
    api.token_status = 401
    api.token_error = code
    with pytest.raises(AccessDeniedError, match=message):
        await login_tokens(api, None, CLIENT_ONLY).get_token()


async def test_logout_closes_an_old_user_session_in_client_credentials_mode(tmp_path):
    api = FakeKnxApi()
    store = TokenStore(tmp_path / "token.json")
    store.save("refresh-0")
    assert await login_tokens(api, store, CLIENT_ONLY).logout() == 204
    assert api.logout_requests[0]["refresh_token"] == "refresh-0"
    assert store.load() == ""
