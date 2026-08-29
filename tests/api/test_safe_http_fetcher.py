"""`SafeHttpFetcher`'s proofs (TASK-0014.4, `docs/specs/phase2-contracts.md`
§14.1-§14.5, ADR 0040). Every test here runs OFFLINE: the only socket any
of them opens is a `127.0.0.1` listener this file itself starts on port 0.

The success path is proven the way §14.1 requires and NOT by a bypass: an
injected `Resolver` returns a public address (`93.184.216.34`) and an
injected `Connector` records the IP it was handed and then dials the local
test server. Admission, canonicalisation, `allowed_domains`, port
admission, literal classification and `all_allowed` all run **unchanged** —
only the two constructor seams differ from production, and the connector
seam is itself the production `SocketConnector` with a substituted
destination, so even the stream implementation under the HTTP layer is the
production one.

Every test is a plain `def test_...()` with `asyncio.run(...)` inside —
this repo has no pytest-asyncio (see `tests/api/conftest.py`'s docstring).
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import pytest

from enterprise_support_agent.adapters.knowledge.safe_http_fetcher import (
    PolicyEnforcingHttpFetcher,
)
from enterprise_support_agent.adapters.knowledge.url_connector_socket import SocketConnector
from enterprise_support_agent.adapters.knowledge.url_resolver_system import SystemResolver
from enterprise_support_agent.ports.url_fetch import (
    ConnectedStream,
    CrawlPolicy,
    FetchRefused,
    FetchRefusalKind,
)

PUBLIC_IP = "93.184.216.34"
USER_AGENT = "EnterpriseSupportAgent-Crawler/1.0 (+ops@example.test)"


# --- local test origin -----------------------------------------------------


class _LocalOrigin:
    """A raw HTTP/1.1 origin on `127.0.0.1:0`. `responder(request_head,
    nth_request)` returns the exact bytes to write back, so a test can
    hand-craft a redirect chain, an oversized body or a chunked body
    without a framework in the way. Records every request head it saw, so
    assertions can be made against the SERVER's view of `Host:` and
    `User-Agent:` (EXP-0014: not against our own call arguments)."""

    def __init__(self, responder: Callable[[bytes, int], bytes]) -> None:
        self._responder = responder
        self.requests: list[bytes] = []
        self.port = 0
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = await reader.read(65536)
            if not chunk:
                break
            head += chunk
        self.requests.append(head)
        writer.write(self._responder(head, len(self.requests)))
        await writer.drain()
        writer.close()


def _ok(body: bytes) -> bytes:
    return (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: text/html\r\n"
        b"Content-Length: " + str(len(body)).encode() + b"\r\n"
        b"Connection: close\r\n\r\n" + body
    )


def _redirect(location: str) -> bytes:
    return (
        b"HTTP/1.1 302 Found\r\n"
        b"Location: " + location.encode() + b"\r\n"
        b"Content-Length: 0\r\n"
        b"Connection: close\r\n\r\n"
    )


# --- injected seams --------------------------------------------------------


class _FixedResolver:
    """Returns a fixed public address for any host. Records every call, so
    a test can assert the fetcher resolved exactly once per hop and never
    re-resolved inside the connection layer."""

    def __init__(self, addrs: tuple[str, ...] = (PUBLIC_IP,)) -> None:
        self._addrs = addrs
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> tuple[str, ...]:
        self.calls.append((host, port))
        return self._addrs


class _RefusingResolver:
    """Fails loudly if resolution is ever attempted — the oracle for
    "refused BEFORE any resolution"."""

    async def resolve(self, host: str, port: int) -> tuple[str, ...]:
        raise AssertionError(f"resolution must not happen for this URL (host={host!r})")


class _LocalConnector:
    """Records the (ip, port, server_hostname, use_tls) it was handed, then
    delegates to the PRODUCTION `SocketConnector` with `127.0.0.1:<test
    port>` substituted for the destination. The stream the HTTP layer then
    talks to is the production stream object."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._inner = SocketConnector(connect_timeout_s=5.0)
        self.calls: list[tuple[str, int, str, bool]] = []

    async def connect(
        self, ip: str, port: int, *, server_hostname: str, use_tls: bool
    ) -> ConnectedStream:
        self.calls.append((ip, port, server_hostname, use_tls))
        return await self._inner.connect(
            "127.0.0.1", self._port, server_hostname=server_hostname, use_tls=False
        )


class _StreamingOrigin:
    """An origin that writes its response INCREMENTALLY, so a test can
    model a hostile shape the byte-at-once `_LocalOrigin` cannot: an
    enormous declared chunk size, or a body dribbled out slowly forever.
    `writer_fn(writer)` owns everything after the request head is read."""

    def __init__(self, writer_fn: Callable[[asyncio.StreamWriter], Awaitable[None]]) -> None:
        self._writer_fn = writer_fn
        self.port = 0
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = await reader.read(65536)
            if not chunk:
                return
            head += chunk
        try:
            await self._writer_fn(writer)
        except (ConnectionResetError, BrokenPipeError):
            pass  # the fetcher hung up early -- which is the point of these tests
        finally:
            writer.close()


class _CountingStream:
    """Wraps a `ConnectedStream` and counts every byte the fetcher
    actually pulls off the socket. The bound this proves is a MEMORY
    bound: `max_body_bytes` is worthless if the fetcher must buffer an
    origin-declared chunk to discover it exceeds the cap."""

    def __init__(self, inner: ConnectedStream) -> None:
        self._inner = inner
        self.bytes_received = 0

    async def send(self, data: bytes) -> None:
        await self._inner.send(data)

    async def receive(self, max_bytes: int) -> bytes:
        chunk = await self._inner.receive(max_bytes)
        self.bytes_received += len(chunk)
        return chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class _CountingConnector(_LocalConnector):
    """`_LocalConnector` whose streams are counted. `total_bytes_received`
    sums every connection this connector opened."""

    def __init__(self, port: int) -> None:
        super().__init__(port)
        self.streams: list[_CountingStream] = []

    async def connect(
        self, ip: str, port: int, *, server_hostname: str, use_tls: bool
    ) -> ConnectedStream:
        stream = _CountingStream(
            await super().connect(ip, port, server_hostname=server_hostname, use_tls=use_tls)
        )
        self.streams.append(stream)
        return stream

    @property
    def total_bytes_received(self) -> int:
        return sum(s.bytes_received for s in self.streams)


class _RefusingConnector:
    """Fails loudly if a connection is ever attempted."""

    async def connect(
        self, ip: str, port: int, *, server_hostname: str, use_tls: bool
    ) -> ConnectedStream:
        raise AssertionError(f"no connection must be attempted (ip={ip!r})")


def _fetcher(resolver: object, connector: object) -> PolicyEnforcingHttpFetcher:
    return PolicyEnforcingHttpFetcher(
        resolver=resolver,  # type: ignore[arg-type]
        connector=connector,  # type: ignore[arg-type]
        user_agent=USER_AGENT,
        connect_timeout_s=5.0,
        read_timeout_s=5.0,
    )


def _policy(*domains: str, ports: tuple[int, ...] = (), max_redirects: int = 5) -> CrawlPolicy:
    return CrawlPolicy(
        allowed_domains=domains, allowed_ports=ports, max_redirects=max_redirects
    )


# --- proofs ----------------------------------------------------------------


def test_success_path_with_injected_public_resolver_and_local_connector() -> None:
    """§14.1's "no runtime bypass": the policy code path is byte-for-byte
    production's; only the resolver and connector differ."""

    async def scenario() -> None:
        origin = _LocalOrigin(lambda head, n: _ok(b"<html>hello</html>"))
        await origin.start()
        try:
            resolver = _FixedResolver()
            connector = _LocalConnector(origin.port)
            response = await _fetcher(resolver, connector).fetch(
                "http://example.test/docs", policy=_policy("example.test"), max_body_bytes=1024
            )
        finally:
            await origin.stop()

        assert response.status == 200
        assert response.body == b"<html>hello</html>"
        assert response.truncated is False
        assert response.final_url == "http://example.test/docs"
        # Steps 1-5 ran: exactly one resolution, for the seed host and its
        # scheme-default port.
        assert resolver.calls == [("example.test", 80)]
        # The SERVER's view, not our call arguments (EXP-0014).
        head = origin.requests[0].decode("latin-1")
        assert "Host: example.test\r\n" in head
        assert f"User-Agent: {USER_AGENT}\r\n" in head

    asyncio.run(scenario())


def test_real_resolver_refuses_a_loopback_decoy_host() -> None:
    """The transport-failure injection (§14.11): the PRODUCTION
    `SystemResolver` against a name that genuinely resolves to loopback.
    The refusal condition is manufactured deliberately (EXP-0007) — it is
    not inferred from an environment that happens to fail — and no
    connection is attempted."""

    async def scenario() -> FetchRefused:
        with pytest.raises(FetchRefused) as excinfo:
            await _fetcher(SystemResolver(), _RefusingConnector()).fetch(
                "http://localhost/whatever",
                policy=_policy("localhost"),
                max_body_bytes=1024,
            )
        return excinfo.value

    refusal = asyncio.run(scenario())
    assert refusal.kind == FetchRefusalKind.ADDRESS_FORBIDDEN
    assert refusal.reason in ("loopback", "unspecified")
    # The refusal never echoes a resolved private address back to a user.
    assert "127.0.0.1" not in str(refusal)
    assert "::1" not in str(refusal)


def test_connection_is_opened_to_the_approved_ip_with_the_original_hostname() -> None:
    """§14.3: the socket goes to the approved IP; the ORIGINAL hostname is
    what `Host:`, SNI and certificate verification see. The connector is
    handed an address literal — never the hostname, never a re-resolution
    (the resolver is called exactly once)."""

    async def scenario() -> None:
        origin = _LocalOrigin(lambda head, n: _ok(b"ok"))
        await origin.start()
        try:
            resolver = _FixedResolver()
            connector = _LocalConnector(origin.port)
            await _fetcher(resolver, connector).fetch(
                "https://example.test/x", policy=_policy("example.test"), max_body_bytes=1024
            )
        finally:
            await origin.stop()

        assert len(connector.calls) == 1
        ip, port, server_hostname, use_tls = connector.calls[0]
        assert ip == PUBLIC_IP  # the value the policy approved
        assert ip in ("93.184.216.34",)  # a literal, not "example.test"
        assert port == 443
        assert server_hostname == "example.test"
        assert use_tls is True
        assert len(resolver.calls) == 1
        assert "Host: example.test\r\n" in origin.requests[0].decode("latin-1")

    asyncio.run(scenario())


def test_redirect_hop_re_runs_the_full_policy() -> None:
    """§14.4: a hop is a NEW fetch — admission, resolution, classification
    and a fresh pinned connection all run again."""

    def responder(head: bytes, n: int) -> bytes:
        return _redirect("http://second.example.test/final") if n == 1 else _ok(b"final")

    async def scenario() -> None:
        origin = _LocalOrigin(responder)
        await origin.start()
        try:
            resolver = _FixedResolver()
            connector = _LocalConnector(origin.port)
            response = await _fetcher(resolver, connector).fetch(
                "http://example.test/start",
                policy=_policy("example.test"),
                max_body_bytes=1024,
            )
        finally:
            await origin.stop()

        assert response.status == 200
        assert response.body == b"final"
        assert response.final_url == "http://second.example.test/final"
        # The WHOLE policy ran again: a second resolution and a second
        # pinned connection, not a continuation of the first.
        assert resolver.calls == [("example.test", 80), ("second.example.test", 80)]
        assert len(connector.calls) == 2
        assert [c[2] for c in connector.calls] == ["example.test", "second.example.test"]
        assert "Host: second.example.test\r\n" in origin.requests[1].decode("latin-1")

    asyncio.run(scenario())


def test_redirect_outside_allowed_domains_is_refused() -> None:
    """§14.4: every hop must land inside `allowed_domains`, or an allowed
    host becomes an open proxy into the rest of the network."""

    async def scenario() -> FetchRefused:
        origin = _LocalOrigin(lambda head, n: _redirect("http://evil.test/loot"))
        await origin.start()
        try:
            with pytest.raises(FetchRefused) as excinfo:
                await _fetcher(_FixedResolver(), _LocalConnector(origin.port)).fetch(
                    "http://example.test/start",
                    policy=_policy("example.test"),
                    max_body_bytes=1024,
                )
        finally:
            await origin.stop()
        return excinfo.value

    refusal = asyncio.run(scenario())
    assert refusal.kind == FetchRefusalKind.REDIRECT_NOT_ALLOWED


def test_sixth_redirect_is_refused() -> None:
    """§14.4: at most 5 hops; the sixth is refused rather than followed."""

    async def scenario() -> tuple[FetchRefused, int]:
        origin = _LocalOrigin(lambda head, n: _redirect(f"http://example.test/hop{n}"))
        await origin.start()
        try:
            connector = _LocalConnector(origin.port)
            with pytest.raises(FetchRefused) as excinfo:
                await _fetcher(_FixedResolver(), connector).fetch(
                    "http://example.test/hop0",
                    policy=_policy("example.test", max_redirects=5),
                    max_body_bytes=1024,
                )
        finally:
            await origin.stop()
        return excinfo.value, len(connector.calls)

    refusal, connections = asyncio.run(scenario())
    assert refusal.kind == FetchRefusalKind.TOO_MANY_REDIRECTS
    # 5 redirects followed => 6 requests made; the 6th Location is refused.
    assert connections == 6


def test_userinfo_url_is_refused_before_any_resolution() -> None:
    """§14.5: userinfo is refused outright, at canonicalisation, before
    anything resolves — `http://allowed.example@169.254.169.254/` reads as
    one host and connects to another."""

    async def scenario() -> FetchRefused:
        with pytest.raises(FetchRefused) as excinfo:
            await _fetcher(_RefusingResolver(), _RefusingConnector()).fetch(
                "http://allowed.example@169.254.169.254/latest/meta-data/",
                policy=_policy("allowed.example", "169.254.169.254"),
                max_body_bytes=1024,
            )
        return excinfo.value

    refusal = asyncio.run(scenario())
    assert refusal.kind == FetchRefusalKind.USERINFO
    # The refusal message never repeats the credential portion.
    assert "allowed.example@" not in str(refusal)


def test_port_outside_allowed_ports_is_refused() -> None:
    """§14.5: the scheme defaults (80/443) are implicitly allowed; any
    other port only when listed in `crawl_config.allowed_ports`."""

    async def scenario() -> FetchRefused:
        with pytest.raises(FetchRefused) as excinfo:
            await _fetcher(_RefusingResolver(), _RefusingConnector()).fetch(
                "http://example.test:8080/x",
                policy=_policy("example.test", ports=(8443,)),
                max_body_bytes=1024,
            )
        return excinfo.value

    refusal = asyncio.run(scenario())
    assert refusal.kind == FetchRefusalKind.PORT_NOT_ALLOWED


def test_trailing_dot_and_idna_hosts_normalise_to_the_same_policy_decision() -> None:
    """§14.5: `example.com.` and `example.com` are ONE host, and a unicode
    host and its IDNA form are one host — they must not produce two
    different policy decisions."""

    async def scenario() -> tuple[list[tuple[str, int]], list[int]]:
        origin = _LocalOrigin(lambda head, n: _ok(b"same"))
        await origin.start()
        try:
            resolver = _FixedResolver()
            fetcher = _fetcher(resolver, _LocalConnector(origin.port))
            policy = _policy("xn--exmple-cua.test")
            statuses = []
            for raw in (
                "http://xn--exmple-cua.test./p",
                "http://exämple.test/p",
                "http://XN--EXMPLE-CUA.TEST/p",
            ):
                response = await fetcher.fetch(raw, policy=policy, max_body_bytes=1024)
                statuses.append(response.status)
        finally:
            await origin.stop()
        return resolver.calls, statuses

    calls, statuses = asyncio.run(scenario())
    assert statuses == [200, 200, 200]
    # All three spellings reached the identical policy decision, against
    # the identical normalised host.
    assert calls == [("xn--exmple-cua.test", 80)] * 3


def test_ambient_proxy_env_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """§14.3: no `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` in the process
    environment may influence a fetch — a proxy the policy did not approve
    is a second egress path. The values below would fail loudly if they
    were ever honoured (`127.0.0.1:1` refuses connections)."""
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")

    async def scenario() -> None:
        origin = _LocalOrigin(lambda head, n: _ok(b"unproxied"))
        await origin.start()
        try:
            connector = _LocalConnector(origin.port)
            response = await _fetcher(_FixedResolver(), connector).fetch(
                "http://example.test/p", policy=_policy("example.test"), max_body_bytes=1024
            )
        finally:
            await origin.stop()
        assert response.body == b"unproxied"
        # The connector still received the address the POLICY approved.
        assert connector.calls[0][0] == PUBLIC_IP

    asyncio.run(scenario())


def test_body_is_capped_and_marked_truncated() -> None:
    """§14.10: a crawler that reads an unbounded body from a host it does
    not control has no memory bound at all."""

    async def scenario() -> None:
        origin = _LocalOrigin(lambda head, n: _ok(b"x" * 100_000))
        await origin.start()
        try:
            response = await _fetcher(_FixedResolver(), _LocalConnector(origin.port)).fetch(
                "http://example.test/big", policy=_policy("example.test"), max_body_bytes=128
            )
        finally:
            await origin.stop()
        assert len(response.body) == 128
        assert response.truncated is True

    asyncio.run(scenario())


def test_chunked_response_body_is_decoded_and_capped() -> None:
    """Not one of §14.11's enumerated proofs, but the HTTP/1.1 layer this
    module owns decodes `Transfer-Encoding: chunked` (an origin may chunk
    even when the request asks for `Connection: close`), and the body cap
    must bound the DECODED bytes, not the wire bytes."""

    def responder(head: bytes, n: int) -> bytes:
        return (
            b"HTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Connection: close\r\n\r\n"
            b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
        )

    async def scenario() -> None:
        origin = _LocalOrigin(responder)
        await origin.start()
        try:
            fetcher = _fetcher(_FixedResolver(), _LocalConnector(origin.port))
            whole = await fetcher.fetch(
                "http://example.test/c", policy=_policy("example.test"), max_body_bytes=1024
            )
            capped = await fetcher.fetch(
                "http://example.test/c", policy=_policy("example.test"), max_body_bytes=7
            )
        finally:
            await origin.stop()
        assert whole.body == b"hello world"
        assert whole.truncated is False
        assert capped.body == b"hello w"
        assert capped.truncated is True

    asyncio.run(scenario())


def test_a_huge_declared_chunk_is_never_buffered_past_the_body_cap() -> None:
    """Review defect D1. `max_body_bytes` is a MEMORY bound, and a bound
    that is only checked after the read has already happened is not one:
    an origin that declares a 20 MB chunk and then sends it must not get
    20 MB of this process's memory before the cap is consulted. The
    declared size is remote input like any other — the fetcher reads at
    most its own remaining allowance, whatever the origin claims.

    Asserted against the bytes that actually cross the injected stream,
    not against the fetcher's own accounting."""
    declared = 20 * 1024 * 1024

    async def dribble(writer: asyncio.StreamWriter) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Connection: close\r\n\r\n" + f"{declared:x}".encode() + b"\r\n"
        )
        await writer.drain()
        # Far more than the cap, far less than the declared size: enough
        # that a fetcher trusting the declaration reads all of it.
        for _ in range(32):
            writer.write(b"x" * 65536)
            await writer.drain()

    async def scenario() -> tuple[object, int]:
        origin = _StreamingOrigin(dribble)
        await origin.start()
        try:
            connector = _CountingConnector(origin.port)
            response = await _fetcher(_FixedResolver(), connector).fetch(
                "http://example.test/huge", policy=_policy("example.test"), max_body_bytes=1000
            )
        finally:
            await origin.stop()
        return response, connector.total_bytes_received

    response, received = asyncio.run(scenario())
    assert response.truncated is True  # type: ignore[attr-defined]
    assert len(response.body) == 1000  # type: ignore[attr-defined]
    # The response head and one chunk-size line are the only overhead the
    # fetcher is entitled to read beyond its own cap.
    assert received <= 1000 + 4096, f"read {received} bytes for a 1000-byte cap"


def test_a_slow_origin_cannot_extend_the_read_timeout_indefinitely() -> None:
    """Review defect D1, second half. A per-read timeout that is re-armed
    on every read is not a bound at all: an origin that sends one byte
    just inside the timeout, forever, holds the connection (and a worker)
    open forever. The timeout must bound the WHOLE response read.

    No `sleep` in the test drives the assertion (EXP-0013) — the slowness
    is the origin's, and the deadline is the injected `read_timeout_s`."""

    async def trickle(writer: asyncio.StreamWriter) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Length: 1000000\r\n"
            b"Connection: close\r\n\r\n"
        )
        await writer.drain()
        while True:
            writer.write(b"x")
            await writer.drain()
            await asyncio.sleep(0.02)

    async def scenario() -> tuple[FetchRefused, float]:
        origin = _StreamingOrigin(trickle)
        await origin.start()
        started = time.monotonic()
        try:
            fetcher = PolicyEnforcingHttpFetcher(
                resolver=_FixedResolver(),  # type: ignore[arg-type]
                connector=_LocalConnector(origin.port),  # type: ignore[arg-type]
                user_agent=USER_AGENT,
                read_timeout_s=0.5,
            )
            with pytest.raises(FetchRefused) as excinfo:
                await fetcher.fetch(
                    "http://example.test/slow",
                    policy=_policy("example.test"),
                    max_body_bytes=1_000_000,
                )
        finally:
            await origin.stop()
        return excinfo.value, time.monotonic() - started

    refusal, elapsed = asyncio.run(scenario())
    assert refusal.kind == FetchRefusalKind.TIMEOUT
    assert elapsed <= 1.0, f"the whole-response deadline did not hold: {elapsed:.2f}s for a 0.5s timeout"
