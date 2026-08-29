"""Production `Connector` (TASK-0014, `docs/specs/phase2-contracts.md`
§14.3, ADR 0040): the ONE place in `src/` that opens an outbound socket
for a URL fetch — pinned by
`tests/invariants/test_outbound_fetch_single_egress.py`.

§14.3, exactly: the socket is opened to the **approved IP**, while the
ORIGINAL hostname is what TLS SNI carries and what the server certificate
is verified against. `asyncio.open_connection(host=<ip>, ...,
server_hostname=<hostname>)` is what expresses that split — `host` is
where the TCP connection goes, `server_hostname` is who the peer must
prove it is. Pinning the address must not weaken certificate
verification: the context below is `ssl.create_default_context()`, which
verifies both the chain and the hostname, and there is no parameter on
this adapter that can turn either off.

Never re-resolves. The `ip` argument is required to be an address literal
the policy has already classified; handing this adapter a hostname would
put a second lookup inside the connection layer and the pin would be gone.

Not imported by `api/main.py`/`create_app()`; constructed by
`safe_http_fetcher_for` (`safe_http_fetcher.py`)."""
from __future__ import annotations

import asyncio
import ssl

__all__ = ["AsyncioStream", "SocketConnector"]


class AsyncioStream:
    """`ConnectedStream` (`ports/url_fetch.py`) over an asyncio
    reader/writer pair. Deliberately thin: framing, header parsing and the
    body cap are the fetcher's, not the transport's."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._closed = False

    async def send(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def receive(self, max_bytes: int) -> bytes:
        """Up to `max_bytes`, or `b""` at end of stream. `read` (not
        `readexactly`) — a short read is normal and the fetcher's own
        loops handle it."""
        return await self._reader.read(max_bytes)

    async def aclose(self) -> None:
        """Idempotent. A peer that already went away turns the close into
        a no-op rather than an error the caller has to special-case."""
        if self._closed:
            return
        self._closed = True
        self._writer.close()
        try:
            await self._writer.wait_closed()
        except (OSError, ssl.SSLError):  # pragma: no cover - peer already gone
            pass


class SocketConnector:
    """`Connector` (`ports/url_fetch.py`). One instance per fetcher;
    stateless, so it is safe to share across concurrent fetches."""

    def __init__(self, *, connect_timeout_s: float) -> None:
        """`connect_timeout_s` is passed in from `Settings`
        (`KNOWLEDGE_CRAWL_CONNECT_TIMEOUT_S`), never read from a
        module-level default here — EXP-0013's rule: the clock is a seam,
        and a timeout a test cannot set is a timeout a test must `sleep`
        to exercise."""
        self._connect_timeout_s = connect_timeout_s

    async def connect(
        self, ip: str, port: int, *, server_hostname: str, use_tls: bool
    ) -> AsyncioStream:
        """Opens a connection to `ip:port`. For TLS, the handshake uses
        `server_hostname` for SNI and verifies the certificate against it
        — the connection goes to the pinned address, the identity checked
        is the original hostname.

        Raises `OSError`/`ssl.SSLError`/`asyncio.TimeoutError`, which the
        fetcher maps to `FetchRefused`. It never returns an unconnected or
        unverified stream."""
        context = ssl.create_default_context() if use_tls else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                host=ip,
                port=port,
                ssl=context,
                server_hostname=server_hostname if use_tls else None,
            ),
            timeout=self._connect_timeout_s,
        )
        return AsyncioStream(reader, writer)
