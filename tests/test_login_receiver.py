"""Test del ricevitore del ritorno del browser durante il login."""

import asyncio
import socket

import pytest

from aura import login_receiver
from aura.login_receiver import RedirectReceiver, is_local_redirect

pytestmark = pytest.mark.anyio


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def request(port: int, raw: bytes) -> tuple[int, str]:
    """Manda una richiesta HTTP grezza e restituisce stato e corpo della risposta."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(raw)
    await writer.drain()
    data = await reader.read()
    writer.close()
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split()[1]) if head else 0
    return status, body.decode()


@pytest.mark.parametrize(
    ("uri", "local"),
    [
        ("http://localhost:5000/redirect", True),
        ("http://127.0.0.1:8765/callback", True),
        ("http://[::1]:8765/callback", True),
        ("https://localhost:5000/redirect", False),
        ("https://app.example.test/callback", False),
        ("http://192.168.1.10:5000/redirect", False),
    ],
)
def test_is_local_redirect(uri, local):
    assert is_local_redirect(uri) is local


async def test_receiver_answers_only_on_the_redirect_path():
    port = free_port()
    receiver = RedirectReceiver(f"http://localhost:{port}/redirect", "127.0.0.1")
    await receiver.start()
    try:
        assert (await request(port, b"GET /favicon.ico HTTP/1.1\r\nHost: x\r\n\r\n"))[0] == 404
        assert (await request(port, b"POST /redirect HTTP/1.1\r\n\r\n"))[0] == 400
        assert (await request(port, b"rotto\r\n\r\n"))[0] == 400
        browser = asyncio.create_task(
            request(port, b"GET /redirect?state=s&code=c HTTP/1.1\r\nHost: x\r\n\r\n")
        )
        assert await receiver.wait(5) == f"http://localhost:{port}/redirect?state=s&code=c"
        assert (await request(port, b"GET /redirect?code=d HTTP/1.1\r\n\r\n"))[0] == 409
        receiver.finish(True, "Login riuscito <b>")
        status, page = await browser
        assert status == 200
        assert "Accesso completato" in page
        assert "&lt;b&gt;" in page
        assert "code=c" not in page
    finally:
        await receiver.stop()


async def test_failed_login_is_shown_in_the_browser():
    port = free_port()
    receiver = RedirectReceiver(f"http://127.0.0.1:{port}/", "127.0.0.1")
    await receiver.start()
    browser = asyncio.create_task(request(port, b"GET /?error=x HTTP/1.1\r\n\r\n"))
    await receiver.wait(5)
    receiver.finish(False, "Login non riuscito: errore.")
    status, page = await browser
    await receiver.stop()
    assert status == 400
    assert "Accesso non riuscito" in page


async def test_stop_tells_the_browser_the_login_was_interrupted():
    port = free_port()
    receiver = RedirectReceiver(f"http://localhost:{port}/redirect", "localhost")
    await receiver.start()
    browser = asyncio.create_task(request(port, b"GET /redirect HTTP/1.1\r\n\r\n"))
    await receiver.wait(5)
    await receiver.stop()
    status, page = await browser
    assert status == 400
    assert "Login interrotto" in page


async def test_browser_page_does_not_wait_forever(monkeypatch):
    monkeypatch.setattr(login_receiver, "_RESULT_TIMEOUT_SECONDS", 0.05)
    port = free_port()
    receiver = RedirectReceiver(f"http://localhost:{port}/redirect", "127.0.0.1")
    await receiver.start()
    try:
        status, page = await request(port, b"GET /redirect HTTP/1.1\r\n\r\n")
        assert status == 400
        assert "Nessun esito" in page
    finally:
        await receiver.stop()


async def test_idle_and_broken_connections_are_closed(monkeypatch):
    monkeypatch.setattr(login_receiver, "_REQUEST_TIMEOUT_SECONDS", 0.05)
    port = free_port()
    receiver = RedirectReceiver(f"http://localhost:{port}/redirect", "127.0.0.1")
    await receiver.start()
    try:
        assert await request(port, b"") == (0, "")
        too_long = b"GET /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n"
        assert (await request(port, too_long))[0] == 0
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
    finally:
        await receiver.stop()


async def test_wait_times_out():
    port = free_port()
    receiver = RedirectReceiver(f"http://localhost:{port}/redirect", "127.0.0.1")
    await receiver.start()
    try:
        with pytest.raises(TimeoutError):
            await receiver.wait(0.05)
    finally:
        await receiver.stop()


async def test_busy_port_is_reported():
    # La porta è occupata sullo stesso indirizzo su cui ascolta il ricevitore: con indirizzi
    # diversi (127.0.0.1 e 0.0.0.0) macOS permette il secondo bind e Linux no.
    with socket.socket() as busy:
        busy.bind(("0.0.0.0", 0))
        busy.listen()
        port = busy.getsockname()[1]
        receiver = RedirectReceiver(f"http://localhost:{port}/redirect", "0.0.0.0")
        with pytest.raises(OSError):
            await receiver.start()
    await receiver.stop()


async def test_falls_back_to_ipv4_when_localhost_cannot_be_used(monkeypatch):
    real_start = asyncio.start_server
    hosts = []

    async def start_server(handler, host, port):
        hosts.append(host)
        if host == "localhost":
            raise OSError("IPv6 non disponibile")
        return await real_start(handler, host, port)

    monkeypatch.setattr(login_receiver.asyncio, "start_server", start_server)
    port = free_port()
    receiver = RedirectReceiver(f"http://localhost:{port}/redirect", "127.0.0.1")
    await receiver.start()
    await receiver.stop()
    assert hosts == ["localhost", "127.0.0.1"]
