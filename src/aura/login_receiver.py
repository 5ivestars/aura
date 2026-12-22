"""Server HTTP locale temporaneo che riceve il redirect OAuth2 di `aura-knx-login`."""

import asyncio
import contextlib
import html
from urllib.parse import urlsplit

__all__ = ["LOCAL_REDIRECT_HOSTS", "RedirectReceiver", "is_local_redirect"]

# Indirizzi di ritorno che il comando può ricevere da solo: solo http verso il computer stesso.
LOCAL_REDIRECT_HOSTS = ("localhost", "127.0.0.1", "::1")
# Quanto si aspetta la riga della richiesta dopo l'apertura di una connessione.
_REQUEST_TIMEOUT_SECONDS = 5.0
# Quanto la pagina del browser aspetta l'esito dello scambio del codice.
_RESULT_TIMEOUT_SECONDS = 120.0
_MAX_HEADER_LINES = 100

_PAGE = """<!doctype html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AURA – {title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:36rem;margin:4rem auto;\
padding:0 1rem;line-height:1.5}}</style>
</head>
<body>
<h1>{title}</h1>
<p>{message}</p>
</body>
</html>
"""


def is_local_redirect(redirect_uri: str) -> bool:
    """True se l'indirizzo di ritorno è http verso il computer stesso."""
    parts = urlsplit(redirect_uri)
    return parts.scheme == "http" and parts.hostname in LOCAL_REDIRECT_HOSTS


class RedirectReceiver:
    """Server HTTP minimo sulla porta dell'indirizzo di ritorno, attivo solo durante il login."""

    def __init__(self, redirect_uri: str, host: str) -> None:
        parts = urlsplit(redirect_uri)
        self.path = parts.path or "/"
        self.port = parts.port or 80
        self._origin = f"{parts.scheme}://{parts.netloc}"
        # Fuori da Docker si ascolta su localhost (IPv4 e IPv6); in Docker su AURA_HOST (0.0.0.0).
        self._hosts = ["localhost", "127.0.0.1"] if host in LOCAL_REDIRECT_HOSTS else [host]
        self._server: asyncio.Server | None = None
        self._received: asyncio.Future[str] | None = None
        self._result: asyncio.Future[tuple[bool, str]] | None = None
        self._answers: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        """Apre la porta; solleva OSError se è occupata o non disponibile."""
        loop = asyncio.get_running_loop()
        self._received = loop.create_future()
        self._result = loop.create_future()
        error: OSError | None = None
        for host in self._hosts:
            try:
                self._server = await asyncio.start_server(self._handle, host, self.port)
            except OSError as exc:
                error = exc
                continue
            return
        assert error is not None
        raise error

    async def wait(self, timeout: float) -> str:
        """Indirizzo di ritorno completo ricevuto dal browser; TimeoutError se non arriva."""
        assert self._received is not None
        return await asyncio.wait_for(asyncio.shield(self._received), timeout)

    def finish(self, ok: bool, message: str) -> None:
        """Esito del login da mostrare nel browser."""
        if self._result is not None and not self._result.done():
            self._result.set_result((ok, message))

    async def stop(self) -> None:
        """Chiude la porta dopo aver risposto al browser."""
        self.finish(False, "Login interrotto: ripetere il comando aura-knx-login.")
        if self._server is None:
            return
        self._server.close()
        if self._answers:
            await asyncio.wait(self._answers, timeout=5)
        self._server.close_clients()
        await self._server.wait_closed()
        self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                target = await asyncio.wait_for(_read_target(reader), _REQUEST_TIMEOUT_SECONDS)
            except TimeoutError, OSError, ValueError:
                return
            await self._answer(writer, target)
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _answer(self, writer: asyncio.StreamWriter, target: str | None) -> None:
        assert self._received is not None and self._result is not None
        if target is None:
            await _respond(writer, 400, "Richiesta non valida", "Qui AURA accetta solo GET.")
            return
        if urlsplit(target).path != self.path:
            await _respond(writer, 404, "Pagina non trovata", "Questa porta serve solo al login.")
            return
        if self._received.done():
            await _respond(
                writer,
                409,
                "Ritorno già ricevuto",
                "AURA ha già ricevuto il ritorno del login: guardare il terminale.",
            )
            return
        task = asyncio.current_task()
        if task is not None:  # pragma: no branch - sempre vero nel gestore della connessione
            self._answers.add(task)
        self._received.set_result(f"{self._origin}{target}")
        try:
            ok, message = await asyncio.wait_for(
                asyncio.shield(self._result), _RESULT_TIMEOUT_SECONDS
            )
        except TimeoutError:
            ok, message = False, "Nessun esito dal comando: guardare il terminale."
        title = "Accesso completato" if ok else "Accesso non riuscito"
        await _respond(writer, 200 if ok else 400, title, message)


async def _read_target(reader: asyncio.StreamReader) -> str | None:
    """Percorso della richiesta GET (con la query), oppure None per altri metodi."""
    request_line = (await reader.readline()).decode("latin-1").split()
    for _ in range(_MAX_HEADER_LINES):
        if (await reader.readline()) in (b"\r\n", b"\n", b""):
            break
    if len(request_line) != 3 or request_line[0] != "GET" or not request_line[1].startswith("/"):
        return None
    return request_line[1]


async def _respond(writer: asyncio.StreamWriter, status: int, title: str, message: str) -> None:
    reasons = {200: "OK", 400: "Bad Request", 404: "Not Found", 409: "Conflict"}
    body = _PAGE.format(title=html.escape(title), message=html.escape(message)).encode("utf-8")
    head = (
        f"HTTP/1.1 {status} {reasons[status]}\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\n"
        "Connection: close\r\n\r\n"
    )
    writer.write(head.encode("ascii") + body)
    with contextlib.suppress(OSError):
        await writer.drain()
