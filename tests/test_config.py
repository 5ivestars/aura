"""Test della configurazione letta dalle variabili d'ambiente."""

import os

import pytest

from aura.config import DEFAULT_LIGHT_TYPES, KnxSettings, Settings
from aura.errors import ConfigError


def test_defaults_without_variables():
    assert Settings.from_env({}) == Settings(
        backend="fake", host="127.0.0.1", port=8000, log_level="INFO"
    )


def test_reads_and_normalizes_variables():
    env = {
        "AURA_BACKEND": " KNX ",
        "AURA_HOST": "0.0.0.0",
        "AURA_PORT": "9000",
        "AURA_LOG_LEVEL": "debug",
        "AURA_KNX_BASE_URL": "https://knx.example.test",
        "AURA_KNX_ACCESS_TOKEN": "token",
    }
    settings = Settings.from_env(env)
    assert (settings.backend, settings.host, settings.port, settings.log_level) == (
        "knx",
        "0.0.0.0",
        9000,
        "DEBUG",
    )


def test_empty_host_falls_back_to_default():
    assert Settings.from_env({"AURA_HOST": "  "}).host == "127.0.0.1"


def test_reads_process_environment(monkeypatch):
    monkeypatch.setenv("AURA_PORT", "8123")
    assert Settings.from_env().port == 8123


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"AURA_BACKEND": "cloud"}, "AURA_BACKEND"),
        ({"AURA_LOG_LEVEL": "verbose"}, "AURA_LOG_LEVEL"),
        ({"AURA_PORT": "abc"}, "numero"),
        ({"AURA_PORT": "0"}, "tra 1 e 65535"),
        ({"AURA_PORT": "70000"}, "tra 1 e 65535"),
    ],
)
def test_rejects_invalid_values(env, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(env)


KNX_OK = {
    "AURA_BACKEND": "knx",
    "AURA_KNX_BASE_URL": "https://knx.example.test/api/v1/",
    "AURA_KNX_ACCESS_TOKEN": "token",
}


def test_knx_variables_are_ignored_with_fake_backend():
    settings = Settings.from_env({"AURA_KNX_BASE_URL": "non è un url"})
    assert settings.knx == KnxSettings()


def test_reads_knx_settings():
    env = {
        **KNX_OK,
        "AURA_KNX_CLIENT_ID": "aura",
        "AURA_KNX_CLIENT_SECRET": "segreto",
        "AURA_KNX_REFRESH_TOKEN": "refresh",
        "AURA_KNX_TOKEN_URL": "https://auth.example.test/token",
        "AURA_KNX_SCOPE": "read write",
        "AURA_KNX_CLIENT_AUTH": "POST",
        "AURA_KNX_TIMEOUT": "5",
        "AURA_KNX_LIGHT_TYPES": " Light , switching ,",
    }
    knx = Settings.from_env(env).knx
    assert knx.base_url == "https://knx.example.test/api/v1"
    assert (knx.client_id, knx.client_secret, knx.refresh_token) == ("aura", "segreto", "refresh")
    assert knx.resolved_token_url == "https://auth.example.test/token"
    assert (knx.scope, knx.timeout, knx.client_auth) == ("read write", 5.0, "post")
    assert knx.light_types == ("light", "switching")


def test_knx_defaults():
    knx = Settings.from_env(KNX_OK).knx
    assert knx.scope == "read"
    assert knx.client_auth == "basic"
    assert knx.timeout == 10.0
    assert knx.light_types == DEFAULT_LIGHT_TYPES


LOGIN_ENV = {
    **KNX_OK,
    "AURA_KNX_ACCESS_TOKEN": "",
    "AURA_KNX_CLIENT_ID": "aura",
    "AURA_KNX_AUTHORIZE_URL": "https://auth.example.test/realms/prova/protocol/openid-connect/auth",
    "AURA_KNX_TOKEN_URL": "https://auth.example.test/realms/prova/protocol/openid-connect/token",
    "AURA_KNX_LOGOUT_URL": "https://auth.example.test/realms/prova/protocol/openid-connect/logout",
    "AURA_KNX_REDIRECT_URI": "http://localhost:8765/callback",
    "AURA_KNX_TOKEN_FILE": "~/aura-config/knx-token.json",
}


def test_reads_user_login_settings():
    knx = Settings.from_env(LOGIN_ENV).knx
    assert knx.user_login
    assert knx.client_secret == ""
    assert knx.redirect_uri == "http://localhost:8765/callback"
    assert knx.logout_url.endswith("/logout")
    assert knx.token_file == os.path.expanduser("~/aura-config/knx-token.json")
    assert not Settings.from_env(KNX_OK).knx.user_login


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"AURA_KNX_TOKEN_URL": ""}, "servono anche AURA_KNX_TOKEN_URL"),
        (
            {"AURA_KNX_CLIENT_ID": "", "AURA_KNX_ACCESS_TOKEN": "t", "AURA_KNX_REDIRECT_URI": ""},
            "servono anche AURA_KNX_CLIENT_ID, AURA_KNX_REDIRECT_URI",
        ),
        ({"AURA_KNX_REDIRECT_URI": "callback"}, "AURA_KNX_REDIRECT_URI deve essere un URL"),
        ({"AURA_KNX_REDIRECT_URI": "ftp://x/cb"}, "AURA_KNX_REDIRECT_URI deve essere un URL"),
        ({"AURA_KNX_AUTHORIZE_URL": "http://auth.example.test"}, "AURA_KNX_AUTHORIZE_URL deve"),
        ({"AURA_KNX_LOGOUT_URL": "http://auth.example.test"}, "AURA_KNX_LOGOUT_URL deve"),
    ],
)
def test_rejects_invalid_user_login(changes, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({**LOGIN_ENV, **changes})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, False), ("", False), ("false", False), ("0", False), ("true", True), (" Sì ", True)],
)
def test_http_trace_flag(raw, expected):
    env = dict(KNX_OK) if raw is None else {**KNX_OK, "AURA_KNX_HTTP_TRACE": raw}
    assert Settings.from_env(env).knx.http_trace is expected


def test_secrets_are_not_in_repr():
    env = {**KNX_OK, "AURA_KNX_CLIENT_ID": "aura", "AURA_KNX_CLIENT_SECRET": "segreto"}
    text = repr(Settings.from_env(env))
    assert "segreto" not in text
    assert "'token'" not in text


@pytest.mark.parametrize(
    "url",
    ["http://localhost:4010", "http://127.0.0.1:4010/api", "http://host.docker.internal:4010"],
)
def test_http_only_for_local_mock(url):
    assert Settings.from_env({**KNX_OK, "AURA_KNX_BASE_URL": url}).knx.base_url == url


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"AURA_KNX_BASE_URL": ""}, "serve AURA_KNX_BASE_URL"),
        ({"AURA_KNX_BASE_URL": "knx.example.test"}, "URL completo"),
        ({"AURA_KNX_BASE_URL": "http://knx.example.test"}, "https"),
        ({"AURA_KNX_TOKEN_URL": "ftp://knx.example.test"}, "AURA_KNX_TOKEN_URL deve usare https"),
        ({"AURA_KNX_ACCESS_TOKEN": ""}, "AURA_KNX_ACCESS_TOKEN oppure AURA_KNX_CLIENT_ID"),
        ({"AURA_KNX_ACCESS_TOKEN": "", "AURA_KNX_CLIENT_ID": "aura"}, "da solo non basta"),
        ({"AURA_KNX_CLIENT_AUTH": "header"}, "AURA_KNX_CLIENT_AUTH deve valere basic o post"),
        ({"AURA_KNX_TIMEOUT": "lento"}, "AURA_KNX_TIMEOUT deve essere un numero"),
        ({"AURA_KNX_TIMEOUT": "0"}, "tra 0 e 120"),
        ({"AURA_KNX_TIMEOUT": "500"}, "tra 0 e 120"),
        ({"AURA_KNX_HTTP_TRACE": "forse"}, "AURA_KNX_HTTP_TRACE deve valere true o false"),
    ],
)
def test_rejects_invalid_knx_settings(changes, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({**KNX_OK, **changes})


CLIENT_ONLY_ENV = {
    **LOGIN_ENV,
    "AURA_KNX_GRANT": " Client_Credentials ",
    "AURA_KNX_CLIENT_SECRET": "segreto",
}


def test_client_credentials_grant_ignores_user_login_settings():
    knx = Settings.from_env(CLIENT_ONLY_ENV).knx
    assert knx.grant == "client_credentials"
    assert knx.client_credentials_only
    assert not knx.user_login
    assert knx.access_mode == "credenziali del client (client_credentials)"
    # Le variabili del login possono restare nel file anche se non valide: non si usano.
    broken_login = {**CLIENT_ONLY_ENV, "AURA_KNX_REDIRECT_URI": "", "AURA_KNX_AUTHORIZE_URL": "x"}
    assert Settings.from_env(broken_login).knx.client_credentials_only


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"AURA_KNX_CLIENT_SECRET": ""}, "client_credentials serve AURA_KNX_CLIENT_SECRET.$"),
        (
            {"AURA_KNX_CLIENT_ID": "", "AURA_KNX_CLIENT_SECRET": "", "AURA_KNX_ACCESS_TOKEN": "t"},
            "servono AURA_KNX_CLIENT_ID e AURA_KNX_CLIENT_SECRET",
        ),
        ({"AURA_KNX_GRANT": "password"}, "AURA_KNX_GRANT deve valere client_credentials o"),
    ],
)
def test_rejects_invalid_grant(changes, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({**CLIENT_ONLY_ENV, **changes})


def test_explicit_user_login_needs_authorize_url():
    env = {**LOGIN_ENV, "AURA_KNX_GRANT": "authorization_code"}
    assert Settings.from_env(env).knx.user_login
    with pytest.raises(ConfigError, match="servono anche AURA_KNX_AUTHORIZE_URL"):
        Settings.from_env({**env, "AURA_KNX_AUTHORIZE_URL": ""})


@pytest.mark.parametrize(
    ("changes", "mode"),
    [
        ({"access_token": "t"}, "token fisso (AURA_KNX_ACCESS_TOKEN)"),
        (
            {"client_id": "aura", "client_secret": "s"},
            "credenziali del client (client_credentials)",
        ),
        ({"client_id": "aura", "refresh_token": "r"}, "refresh token del client"),
        (
            {"client_id": "aura", "authorize_url": "https://a"},
            "login dell'utente (authorization_code)",
        ),
        (
            {"client_id": "aura", "authorize_url": "https://a", "grant": "client_credentials"},
            "credenziali del client (client_credentials)",
        ),
    ],
)
def test_access_mode(changes, mode):
    assert KnxSettings(base_url="https://knx.example.test", **changes).access_mode == mode
