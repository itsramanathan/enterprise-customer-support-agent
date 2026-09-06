"""Regression guard for `LIM-live-stack-test-races` (TASK-0015.7).

FILENAME PENDING the orchestrator's ruling: the brief's named deliverable is
`tests/invariants/test_infra_tests_do_not_share_the_app_database.py`, which
describes a fix the evidence does not support (see the module note below).
This file is the retry guard; it is committed under whatever name the
orchestrator rules.

WHAT THE EVIDENCE ACTUALLY SHOWED
`.harness/sanctioned-exceptions.yaml` records the cause as "infra tests share
the compose database with the live reconciler and worker". Measured against
the compose stack, that is not what happened:

  * All three backend failures in `.harness/evidence/regate-2026-08-30/`
    (gate-TASK-0008/0012/0014.try1) are ONE shape, not three. In each log the
    `ConnectionError: PostgreSQL server at "localhost:55432" rejected SSL
    upgrade` (asyncpg/connect_utils.py:977) IS the failing test's own
    traceback — in 0008 inside the finalize call, in 0012 inside
    `_insert_agent`, in 0014 inside `infra_workspace`'s TEARDOWN. No row was
    released by a live container; a connection was refused.
  * The stack holds 3 client backends against `max_connections=100`.
    Forcing real saturation (250 concurrent connects) raises
    `TooManyConnectionsError: sorry, too many clients already` — a different
    error entirely. Saturation was never the cause.
  * Per asyncpg's `TLSUpgradeProto.data_received`, "rejected SSL upgrade"
    means the reply to the SSLRequest was neither `S` nor `N` — i.e. an
    ErrorResponse from a postmaster momentarily refusing new connections.

A second database would sit on the same postmaster behind the same socket, so
it would not have prevented any of these. The fix is therefore to retry the
refused CONNECTION, not to move the data.

WHY A PROXY RATHER THAN RESTARTING THE CONTAINER
Restarting Postgres does produce this error, but only as one draw from a
family (ECONNREFUSED, connection_lost, CannotConnectNow) and it takes the
stack down under every other test. The proxy below reproduces the exact
recorded shape deterministically and offline: it answers the first `refusals`
SSLRequests with the ErrorResponse tag a refusing postmaster sends, and
forwards every later connection to the real compose Postgres.
"""
from __future__ import annotations

import asyncio
from typing import Any

import asyncpg
import asyncpg.connect_utils
import pytest

from enterprise_support_agent.api.config import Settings

# The postmaster's ErrorResponse message tag. Any reply that is not `S`/`N`
# produces asyncpg's "rejected SSL upgrade"; `E` is what a postmaster that is
# refusing connections actually sends, so the reproduction matches the log
# byte for byte rather than merely producing a similar-looking error.
_ERROR_RESPONSE_TAG = b"E"
_SSL_REQUEST_BYTES = 8
_RECORDED_ERROR_FRAGMENT = "rejected SSL upgrade"


class _MomentarilyRefusingProxy:
    """Fronts the real compose Postgres, refusing the first `refusals`
    connections the way a postmaster that is not accepting them does, then
    forwarding transparently."""

    def __init__(self, upstream_host: str, upstream_port: int, *, refusals: int) -> None:
        self._upstream_host = upstream_host
        self._upstream_port = upstream_port
        self._refusals = refusals
        self.connections_seen = 0
        # asyncio.Server, not AbstractServer: only the concrete class exposes
        # `.sockets`, which is how the ephemeral port is discovered below.
        self._server: asyncio.Server | None = None

    async def __aenter__(self) -> "_MomentarilyRefusingProxy":
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *_: Any) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.sockets[0].getsockname()[1])

    async def _handle(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        self.connections_seen += 1
        if self.connections_seen <= self._refusals:
            try:
                # Drain the SSLRequest first, then answer with the error tag.
                # Closing without reading would leave unread bytes and yield
                # an RST (ConnectionResetError) instead of the recorded shape.
                await asyncio.wait_for(client_reader.read(_SSL_REQUEST_BYTES), timeout=5)
                client_writer.write(_ERROR_RESPONSE_TAG)
                await client_writer.drain()
            except (OSError, asyncio.TimeoutError):
                pass
            finally:
                client_writer.close()
            return

        upstream_reader, upstream_writer = await asyncio.open_connection(
            self._upstream_host, self._upstream_port
        )

        async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while chunk := await reader.read(65536):
                    writer.write(chunk)
                    await writer.drain()
            except OSError:
                pass
            finally:
                try:
                    writer.close()
                except OSError:
                    pass

        await asyncio.gather(
            _pipe(client_reader, upstream_writer),
            _pipe(upstream_reader, client_writer),
        )


def _upstream(settings: Settings) -> tuple[str, int, str]:
    """Host, port and a DSN-template for the real compose Postgres."""
    dsn = settings.database_url
    assert dsn is not None
    from urllib.parse import urlsplit

    parts = urlsplit(dsn)
    assert parts.hostname is not None and parts.port is not None
    # Rebuild through the proxy port, preserving credentials and database.
    template = dsn.replace(f"@{parts.hostname}:{parts.port}/", "@127.0.0.1:{port}/")
    return parts.hostname, parts.port, template


@pytest.mark.infra
def test_the_recorded_refusal_shape_is_reproduced_exactly(infra_settings: Settings) -> None:
    """The reproduction is honest: it must produce the STRING THE LOGS
    RECORDED, not merely some connection error. Without this leg the two
    tests below could pass against a reproduction that never resembled the
    real flake. Asserted with the retry deliberately bypassed."""
    host, port, template = _upstream(infra_settings)

    async def _scenario() -> str:
        async with _MomentarilyRefusingProxy(host, port, refusals=1) as proxy:
            patched = asyncpg.connect_utils._connect  # noqa: SLF001
            raw = getattr(patched, "__wrapped__", None)
            assert raw is not None, (
                "the autouse retry fixture is not installed, so this leg would "
                "prove nothing about the unretried shape"
            )
            asyncpg.connect_utils._connect = raw  # noqa: SLF001
            try:
                await asyncpg.connect(template.format(port=proxy.port), timeout=10)
            except ConnectionError as exc:
                return str(exc)
            finally:
                asyncpg.connect_utils._connect = patched  # noqa: SLF001
        raise AssertionError("the proxy did not refuse the connection")

    message = asyncio.run(_scenario())
    assert _RECORDED_ERROR_FRAGMENT in message, (
        f"reproduction produced {message!r}, which is not the recorded shape "
        f"({_RECORDED_ERROR_FRAGMENT!r}) — the guard below would be proving "
        "something other than the flake it exists for"
    )


@pytest.mark.infra
def test_a_momentarily_refused_connection_is_absorbed(infra_settings: Settings) -> None:
    """The fix. A postmaster that refuses a connection and then accepts —
    the recorded flake — must not fail a test."""
    host, port, template = _upstream(infra_settings)

    async def _scenario() -> str:
        async with _MomentarilyRefusingProxy(host, port, refusals=1) as proxy:
            connection = await asyncpg.connect(template.format(port=proxy.port), timeout=10)
            try:
                return str(await connection.fetchval("SELECT current_database()"))
            finally:
                await connection.close()

    assert asyncio.run(_scenario())


@pytest.mark.infra
def test_a_permanently_refusing_endpoint_still_fails(infra_settings: Settings) -> None:
    """The negative leg, and the reason this is a fix rather than a mask. The
    retry budget is bounded: an endpoint that is genuinely down still raises,
    so `infra_workspace` still reaches its loud SKIPPED-BLOCKING path and an
    unproven infra claim can never read as a pass (harness-fix-plan M8)."""
    host, port, template = _upstream(infra_settings)

    async def _scenario() -> None:
        async with _MomentarilyRefusingProxy(host, port, refusals=10_000) as proxy:
            await asyncpg.connect(template.format(port=proxy.port), timeout=10)

    with pytest.raises(ConnectionError) as raised:
        asyncio.run(_scenario())
    assert _RECORDED_ERROR_FRAGMENT in str(raised.value)
