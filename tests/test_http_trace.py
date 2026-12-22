"""Test della traccia HTTP (AURA_KNX_HTTP_TRACE): scambi completi, segreti mascherati."""

import base64
import logging
from datetime import timedelta

import httpx2
import pytest
from knx_api import BASE_URL, FakeKnxApi

from aura import http_trace
from aura.config import KnxSettings
from aura.errors import AccessDeniedError
from aura.http_trace import format_exchange, mask
from aura.knx_client import KnxApiClient

pytestmark = pytest.mark.anyio

TRACED = KnxSettings(
    base_url=BASE_URL,
    client_id="aura",
    client_secret="segreto",
    refresh_token="rinnovo-0",
    http_trace=True,
)


def exchange(response: httpx2.Response, request: httpx2.Request) -> str:
    response.request = request
    return format_exchange(response)


async def test_trace_is_off_by_default(caplog):
    caplog.set_level(logging.INFO)
    api = FakeKnxApi()
    settings = KnxSettings(base_url=BASE_URL, access_token="token-di-prova")
    await KnxApiClient(settings, transport=api.transport()).get_collection("/installations")
    assert "Traccia HTTP" not in caplog.text


async def test_trace_shows_whole_exchange_without_secrets(caplog):
    caplog.set_level(logging.INFO)
    api = FakeKnxApi()
    await KnxApiClient(TRACED, transport=api.transport()).get_collection("/installations")
    text = caplog.text
    assert "Traccia HTTP attiva" in text
    assert f">>> POST {BASE_URL}/oauth/access" in text
    assert "authorization: Basic <nascosto: client id 4 caratteri; secret 7 caratteri>" in text
    assert "    grant_type=refresh_token\n    refresh_token=<nascosto: 9 caratteri>" in text
    assert "<<< HTTP/1.1 200 OK" in text
    assert '"access_token": "<nascosto: 7 caratteri>"' in text
    assert '"token_type": "Bearer"' in text
    assert f">>> GET {BASE_URL}/installations?page%5Bnumber%5D=0" in text
    assert "authorization: Bearer <nascosto: 7 caratteri>" in text
    assert '"title": "Casa di prova"' in text
    for secret in ("segreto", "token-1", "rinnovo-0", "refresh-1", "YXVyYTpzZWdyZXRv"):
        assert secret not in text


async def test_trace_of_rejected_token_with_html_page(caplog):
    caplog.set_level(logging.INFO)
    page = "<html><body>Accesso negato dal gateway</body></html>"

    def handler(request):
        headers = {"Content-Type": "text/html", "WWW-Authenticate": 'Bearer realm="api"'}
        return httpx2.Response(401, text=page, headers=headers)

    settings = KnxSettings(
        base_url=BASE_URL,
        client_id=" aura",
        client_secret="'segreto'",
        refresh_token="rinnovo-0",
        client_auth="post",
        http_trace=True,
    )
    client = KnxApiClient(settings, transport=httpx2.MockTransport(handler))
    with pytest.raises(AccessDeniedError, match="Autenticazione rifiutata"):
        await client.get_collection("/installations")
    text = caplog.text
    warning = "attenzione: spazi o virgolette ai bordi"
    assert f"client_id=<nascosto: 5 caratteri, {warning}>" in text
    assert f"client_secret=<nascosto: 9 caratteri, {warning}>" in text
    assert "<<< HTTP/1.1 401 Unauthorized" in text
    assert 'www-authenticate: Bearer realm="api"' in text
    assert f"<<< corpo ({len(page)} byte):\n    {page}" in text
    assert "segreto" not in text


async def test_trace_never_breaks_a_request(monkeypatch, caplog):
    def broken(response):
        raise ValueError("formato")

    monkeypatch.setattr(http_trace, "format_exchange", broken)
    api = FakeKnxApi()
    client = KnxApiClient(TRACED, transport=api.transport())
    assert await client.get_collection("/installations")
    assert "Traccia HTTP non riuscita" in caplog.text


def test_mask_shows_only_length():
    assert mask("abc") == "<nascosto: 3 caratteri>"
    assert mask("") == "<nascosto: 0 caratteri>"
    assert mask(" abc") == "<nascosto: 4 caratteri, attenzione: spazi o virgolette ai bordi>"
    assert mask('abc"').endswith("attenzione: spazi o virgolette ai bordi>")
    assert mask(12345) == "<nascosto>"


def test_json_secrets_are_masked_at_any_depth():
    body = {"items": [{"id_token": "abc", "name": "x"}], "client_secret": 42}
    text = exchange(httpx2.Response(200, json=body), httpx2.Request("GET", f"{BASE_URL}/x"))
    assert '"id_token": "<nascosto: 3 caratteri>"' in text
    assert '"name": "x"' in text
    assert '"client_secret": "<nascosto>"' in text


def test_request_json_body_and_query_secrets_are_masked():
    request = httpx2.Request(
        "POST",
        f"{BASE_URL}/oauth/access?code=abc123&state=s1",
        json={"password": "pw", "user": "mario"},
        headers={"Cookie": "sessione=1", "X-Api-Key": "chiave"},
    )
    text = exchange(httpx2.Response(204), request)
    assert f">>> POST {BASE_URL}/oauth/access?code=<nascosto: 6 caratteri>&state=s1" in text
    assert '"password": "<nascosto: 2 caratteri>"' in text
    assert '"user": "mario"' in text
    assert "cookie: <nascosto: 10 caratteri>" in text
    assert "x-api-key: <nascosto: 6 caratteri>" in text
    assert "<<< corpo vuoto" in text
    for secret in ("abc123", "chiave", "sessione"):
        assert secret not in text


@pytest.mark.parametrize(
    ("header", "shown"),
    [
        ("Basic !!!", "Basic <nascosto: 3 caratteri>"),
        (f"Basic {base64.b64encode(b'solo-id').decode()}", "Basic <nascosto: 12 caratteri>"),
        ("Digest abc", "<nascosto: 10 caratteri>"),
    ],
)
def test_unusual_authorization_headers_are_masked(header, shown):
    request = httpx2.Request("GET", f"{BASE_URL}/x", headers={"Authorization": header})
    assert f"authorization: {shown}" in exchange(httpx2.Response(200), request)


def test_long_and_invalid_bodies(monkeypatch):
    monkeypatch.setattr(http_trace, "_MAX_BODY_CHARS", 10)
    request = httpx2.Request("GET", f"{BASE_URL}/x")
    text = exchange(httpx2.Response(500, content=b"{non json" + b"x" * 20), request)
    assert "<<< HTTP/1.1 500 Internal Server Error" in text
    assert "    {non jsonx\n    … troncato: 29 caratteri in tutto" in text


def test_streamed_request_body_is_not_read():
    async def chunks():
        yield b"dati"

    request = httpx2.Request("POST", f"{BASE_URL}/x", content=chunks())
    assert "(corpo in streaming, non mostrato)" in exchange(httpx2.Response(200), request)


def test_elapsed_time_is_shown_when_known():
    response = httpx2.Response(200)
    response.elapsed = timedelta(milliseconds=120)
    text = exchange(response, httpx2.Request("GET", f"{BASE_URL}/x"))
    assert "<<< HTTP/1.1 200 OK (0.12 s)" in text
