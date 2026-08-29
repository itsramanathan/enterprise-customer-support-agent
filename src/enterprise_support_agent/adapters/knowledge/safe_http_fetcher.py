"""The URL security kernel's policy engine (TASK-0014,
`docs/specs/phase2-contracts.md` §14.1-§14.5, ADR 0040).

**No runtime bypass.** The `Resolver`/`Connector` Protocols are constructor
parameters with production defaults, and they are the ONLY seams. A test
injects a resolver returning `93.184.216.34` and a connector that dials
`127.0.0.1:<test port>` — but canonicalisation, port admission,
`allowed_domains`, literal classification and `all_allowed` run unchanged,
so the success-path test exercises the same admission code the production
path does. Nothing in `fetch` consults an env var, a settings flag, or a
"skip policy" argument to reach the network differently.

**Ambient network configuration cannot influence a fetch** (§14.3). This
module speaks HTTP/1.1 itself over an injected `ConnectedStream` rather
than through an HTTP client library, so `trust_env=False` is satisfied by
construction: there is no client here to read `HTTP_PROXY`, `ALL_PROXY`,
`NO_PROXY` or `.netrc`, and no code path that could. (§14.3 names
`trust_env=False` because the brief assumed `httpx`; the brief's own
fallback — "`asyncio.open_connection` plus a minimal HTTP/1.1 request
writer … Either is acceptable; the pinning and the `Host`/SNI/cert triple
are what the contract binds, not the library" — is what is implemented,
and it is the stronger form of the same clause. `tests/api/
test_safe_http_fetcher.py::test_ambient_proxy_env_is_ignored` proves it
empirically rather than by inspection.) It is also what makes the port's
seam honest: the HTTP layer runs on top of the *abstract* stream in both
test and production, so there is no protocol layer that only production
sees.

**Two deliberate bounds on remote input.** The response head is read under
`_MAX_HEADER_BYTES` — unbounded headers are the same missing memory bound
§14.10's body cap exists for — and the body under the caller's
`max_body_bytes`, decoded from `Transfer-Encoding: chunked` where the
origin uses it. The request asks for `Accept-Encoding: identity` and
`Connection: close`, so no content codec and no connection reuse are in
play; a decompression bound of the kind §14.8 needs is deliberately NOT
here, because nothing here decompresses.

**No parsing of the fetched body.** It is `bytes`. Extraction is
TASK-0015's, through the existing parser sandbox — a fetcher that parsed
hostile HTML would be doing structural work on untrusted input outside
that boundary.

Not imported by `api/main.py`/`create_app()`: TASK-0015's crawl stage
constructs the fetcher via `safe_http_fetcher_for(settings)` once it
claims a sync job, exactly as the worker constructs a `MalwareScanner` via
`malware_scanner_for`."""
from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from enterprise_support_agent.adapters.knowledge.url_connector_socket import SocketConnector
from enterprise_support_agent.adapters.knowledge.url_resolver_system import SystemResolver
from enterprise_support_agent.knowledge.url.address_policy import all_allowed, classify_host_literal
from enterprise_support_agent.knowledge.url.canonical import (
    CanonicalisationError,
    canonicalise,
    resolve_relative,
)
from enterprise_support_agent.ports.url_fetch import (
    ConnectedStream,
    Connector,
    CrawlPolicy,
    FetchRefusalKind,
    FetchRefused,
    FetchResponse,
    Resolver,
    SafeHttpFetcher,
)

if TYPE_CHECKING:  # pragma: no cover - typing only, keeps api/ out of the runtime import graph
    from enterprise_support_agent.api.config import Settings

__all__ = ["PolicyEnforcingHttpFetcher", "crawl_user_agent", "safe_http_fetcher_for"]

_DEFAULT_PORTS = {"http": 80, "https": 443}
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# The response head (status line + headers) an origin may send before the
# fetch is refused. Not a §14.10 knob: it bounds a protocol artefact, not a
# document, and an origin needing more than 64 KiB of headers is refused
# rather than given a tunable.
_MAX_HEADER_BYTES = 65_536
_CHUNK_LINE_MAX = 1_024
_READ_CHUNK = 65_536
# How much a single head-probing read may pull in. The head's terminator
# must be searched for, so SOME read-ahead past it is unavoidable; this is
# the bound on how much of that a hostile origin gets to choose, and it is
# what keeps the bytes read for a small `max_body_bytes` close to the cap
# rather than close to `_READ_CHUNK` (review defect D1).
_HEAD_PROBE = 1_024


def crawl_user_agent(settings: "Settings") -> str:
    """§14.10's `f"{ua} (+{contact})"`, and the one place the contact
    requirement is enforced.

    §14.10's letter says an absent `KNOWLEDGE_CRAWL_CONTACT` fails
    `Settings` construction. It is enforced HERE instead, for the reason
    `tests/api/test_url_fetch_settings.py`'s docstring records at length:
    a `Settings` that cannot be constructed without a variable the
    repo-root `.env` does not set would make every `Settings()` call site
    in the repo raise. `test_knowledge_config_fields.py` records the same
    deviation for `knowledge_embedding_provider`. The requirement itself
    is not weakened — every fetcher construction routes through this
    function, so an unattributed crawler still cannot reach the network,
    which is what §14.7's reasoning ("an unattributed crawler with no way
    to be contacted is what gets a netblock banned") is actually about."""
    contact = settings.knowledge_crawl_contact.strip()
    if not contact:
        raise ValueError(
            "knowledge_crawl_contact must be set to a non-empty contact "
            "(KNOWLEDGE_CRAWL_CONTACT): the crawler's User-Agent is "
            'f"{user_agent} (+{contact})" and an unattributed crawler is refused'
        )
    return f"{settings.knowledge_crawl_user_agent.strip()} (+{contact})"


def safe_http_fetcher_for(
    settings: "Settings",
    *,
    resolver: Resolver | None = None,
    connector: Connector | None = None,
) -> SafeHttpFetcher:
    """The configured fetcher. `resolver`/`connector` default to the
    production seams (`SystemResolver`, `SocketConnector`) and exist so a
    test can substitute them WITHOUT the policy path changing — the same
    shape as `create_app(now=...)`'s clock seam (EXP-0013), and never a
    "skip policy" flag.

    Called by TASK-0015's crawl stage, NOT by `create_app()`: wiring an
    adapter into the API process changes INV-PROVIDER-0001's reachable
    floor, which is a claim this task has no conformance proof for."""
    # Review defect D3 / owner decision: EAGERLY, and as the first
    # statement — not merely as one argument among several, whose
    # evaluation order a later edit could reorder. No fetcher object can
    # exist without a contact, so the misconfiguration surfaces where an
    # operator can still act on it rather than mid-crawl.
    user_agent = crawl_user_agent(settings)
    return PolicyEnforcingHttpFetcher(
        resolver=resolver if resolver is not None else SystemResolver(),
        connector=connector
        if connector is not None
        else SocketConnector(connect_timeout_s=float(settings.knowledge_crawl_connect_timeout_s)),
        user_agent=user_agent,
        read_timeout_s=float(settings.knowledge_crawl_read_timeout_s),
    )


def _split_canonical(url: str) -> tuple[str, str, int, str]:
    """`(scheme, host, port, request_target)` for an ALREADY canonical URL
    (`canonicalise`'s output shape: `scheme://host[:port]path[?query]`,
    with the scheme's default port removed and no fragment). Parsing the
    canonical form by hand rather than re-running `urlsplit` keeps one
    parser in the pipeline — two parsers that disagree about where the
    host ends is the whole class of bug §14.5 exists to close.

    `host` keeps its brackets for an IPv6 literal, because that is the
    form both the `Host:` header and `classify_host_literal` expect."""
    scheme, _, rest = url.partition("://")
    boundary = len(rest)
    for sep in ("/", "?"):
        pos = rest.find(sep)
        if pos != -1 and pos < boundary:
            boundary = pos
    authority, target = rest[:boundary], rest[boundary:]
    if authority.startswith("["):
        close = authority.index("]")
        host = authority[: close + 1]
        port_str = authority[close + 2 :] if len(authority) > close + 1 else ""
    else:
        host, _, port_str = authority.partition(":")
    port = int(port_str) if port_str else _DEFAULT_PORTS[scheme]
    return scheme, host, port, target or "/"


def _host_admitted(host: str, allowed_domains: tuple[str, ...]) -> bool:
    """Exact host, or a subdomain of a listed domain — `example.com`
    admits `a.example.com` and never `notexample.com` (a suffix test
    without the dot is exactly that bug). Listed domains are compared
    case-insensitively with a trailing dot stripped, so a policy written
    `Example.com.` and a host `example.com` are one entry (§14.5)."""
    host_l = host.lower().rstrip(".")
    for domain in allowed_domains:
        domain_l = domain.lower().rstrip(".")
        if not domain_l:
            continue
        if host_l == domain_l or host_l.endswith("." + domain_l):
            return True
    return False


class _HeadTooLarge(Exception):
    """Internal: the response head exceeded `_MAX_HEADER_BYTES`."""


class _BufferedReader:
    """A read-ahead buffer over a `ConnectedStream`, under TWO bounds that
    each close a defect the other does not (review defect D1).

    **A whole-response deadline, not a per-read timeout.** `read_timeout_s`
    becomes a single monotonic deadline set when the reader is created, and
    every read waits at most what is left of it. A per-read timeout that is
    re-armed on each read is not a bound at all: an origin that sends one
    byte just inside the timeout, forever, holds this connection — and the
    worker running it — open forever, without ever timing out. The deadline
    is a constructor parameter sourced from `Settings`, never a module
    default read inside the loop (EXP-0013).

    **Reads are sized by the CALLER's remaining allowance.** `_fill` asks
    the stream for what the caller still needs (capped at `_READ_CHUNK`),
    so a caller that may accept 1_000 more bytes cannot be made to buffer
    more than that. The head is probed in small increments for the same
    reason — its terminator has to be searched for, so some read-ahead is
    unavoidable, and `_HEAD_PROBE` is how much of it a hostile origin gets
    to choose."""

    def __init__(self, stream: ConnectedStream, read_timeout_s: float) -> None:
        self._stream = stream
        self._deadline = time.monotonic() + read_timeout_s
        self._buf = bytearray()
        self.eof = False

    def _time_left(self) -> float:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise asyncio.TimeoutError
        return left

    async def _fill(self, want: int) -> bool:
        if self.eof:
            return False
        chunk = await asyncio.wait_for(
            self._stream.receive(max(1, min(want, _READ_CHUNK))), timeout=self._time_left()
        )
        if not chunk:
            self.eof = True
            return False
        self._buf.extend(chunk)
        return True

    async def read_until(self, separator: bytes, limit: int) -> bytes:
        """Everything up to and including `separator`. Raises
        `_HeadTooLarge` if `limit` bytes arrive without it, and at EOF
        without it."""
        while True:
            pos = self._buf.find(separator)
            if pos != -1:
                out = bytes(self._buf[: pos + len(separator)])
                del self._buf[: pos + len(separator)]
                return out
            if len(self._buf) > limit:
                raise _HeadTooLarge
            if not await self._fill(_HEAD_PROBE):
                raise _HeadTooLarge

    async def read_up_to(self, count: int) -> bytes:
        """Exactly `count` bytes, or fewer at end of stream. Never reads
        more than `count` beyond what is already buffered."""
        while len(self._buf) < count and await self._fill(count - len(self._buf)):
            pass
        take = min(count, len(self._buf))
        out = bytes(self._buf[:take])
        del self._buf[:take]
        return out


class PolicyEnforcingHttpFetcher:
    """`SafeHttpFetcher` (`ports/url_fetch.py`). Stateless between calls;
    safe to share across concurrent fetches."""

    def __init__(
        self,
        *,
        resolver: Resolver,
        connector: Connector,
        user_agent: str,
        read_timeout_s: float,
    ) -> None:
        """No connect timeout here: the connector owns it
        (`SocketConnector(connect_timeout_s=...)`), and a second copy on
        this object was dead state that could only ever drift from the
        one actually applied to a socket."""
        self._resolver = resolver
        self._connector = connector
        self._user_agent = user_agent
        self._read_timeout_s = read_timeout_s

    async def fetch(self, url: str, *, policy: CrawlPolicy, max_body_bytes: int) -> FetchResponse:
        """§14.1-§14.5's eight steps, in the order the contract fixes
        them. A hop is not a continuation of an approved fetch; it is a
        new fetch that happens to have been requested by a remote
        server, so the loop below re-enters at step 1 every time."""
        current = self._canonicalise(url, is_redirect=False)
        hops = 0
        while True:
            # Steps 2-6: admission, classification, pinned connection.
            scheme, host, port, target = _split_canonical(current)
            self._check_port(scheme, port, policy)
            self._check_domain(host, policy, is_redirect=hops > 0)
            approved_ip = await self._approved_address(host, port)
            stream = await self._connect(approved_ip, port, host, scheme)

            # Step 7: the exchange, under both bounds.
            try:
                status, headers, body, truncated = await self._exchange(
                    stream,
                    host=host,
                    port=port,
                    scheme=scheme,
                    target=target,
                    max_body_bytes=max_body_bytes,
                )
            finally:
                await stream.aclose()

            # Step 8: a 3xx WITH a Location is a new fetch; without one it
            # is just a response.
            location = headers.get("location")
            if status in _REDIRECT_STATUSES and location:
                if hops >= policy.max_redirects:
                    raise FetchRefused(
                        FetchRefusalKind.TOO_MANY_REDIRECTS,
                        f"more than {policy.max_redirects} redirects",
                    )
                current = self._canonicalise(location, is_redirect=True, base=current)
                hops += 1
                continue

            return FetchResponse(
                final_url=current,
                status=status,
                headers=headers,
                body=body,
                truncated=truncated,
            )

    # --- step 1 ------------------------------------------------------------

    def _canonicalise(self, raw: str, *, is_redirect: bool, base: str = "") -> str:
        """Step 1, and where userinfo is refused BEFORE anything resolves.
        A `CanonicalisationError` becomes a `FetchRefused` whose kind is
        the canonicaliser's kind, unchanged — the two vocabularies overlap
        1:1 by construction (`ports/url_fetch.py`'s `FetchRefusalKind`),
        so a refusal is never re-labelled on its way out."""
        try:
            return resolve_relative(base, raw) if is_redirect else canonicalise(raw)
        except CanonicalisationError as exc:
            raise FetchRefused(exc.kind, f"URL refused at canonicalisation: {exc.kind}") from None

    # --- steps 2-3 ---------------------------------------------------------

    def _check_port(self, scheme: str, port: int, policy: CrawlPolicy) -> None:
        """§14.5: the scheme defaults (80 for http, 443 for https) are
        always implicitly allowed; any other port only when listed in
        `policy.allowed_ports`."""
        if port == _DEFAULT_PORTS[scheme]:
            return
        if port in policy.allowed_ports:
            return
        raise FetchRefused(
            FetchRefusalKind.PORT_NOT_ALLOWED, f"port {port} is not in the allowed set"
        )

    def _check_domain(self, host: str, policy: CrawlPolicy, *, is_redirect: bool) -> None:
        """§14.4/§14.5. On hop 0 this is the seed check; on every later hop
        it is the redirect containment check, and the two carry DIFFERENT
        kinds because they are different failures — a seed the operator
        configured wrongly, versus an origin trying to walk the crawler
        somewhere else."""
        if _host_admitted(host, policy.allowed_domains):
            return
        if is_redirect:
            raise FetchRefused(
                FetchRefusalKind.REDIRECT_NOT_ALLOWED,
                "a redirect left the allowed domains and was not followed",
            )
        raise FetchRefused(
            FetchRefusalKind.DOMAIN_NOT_ALLOWED, "this address is not in the allowed domains"
        )

    # --- steps 4-5 ---------------------------------------------------------

    async def _approved_address(self, host: str, port: int) -> str:
        """Steps 4 and 5, and the ONLY place an address is approved. The
        returned literal is an element of the very tuple that was just
        classified — never a re-resolution, never the hostname — so the
        address the policy approved and the address the socket reaches are
        the same value (§14.1's whole point).

        No range test is re-implemented here: `classify_host_literal` and
        `all_allowed` (`knowledge/url/address_policy.py`) are the single
        place that decides whether an address is allowed. A second such
        place is the defect this design exists to prevent."""
        literal_verdict = classify_host_literal(host)
        if literal_verdict is not None:
            if not literal_verdict.allowed:
                raise self._address_refusal(literal_verdict.reason)
            return host[1:-1] if host.startswith("[") else host

        try:
            addresses = await self._resolver.resolve(host, port)
        except FetchRefused:
            raise
        except (OSError, asyncio.TimeoutError) as exc:
            # The message names nothing about the host's addresses.
            raise FetchRefused(
                FetchRefusalKind.TRANSPORT, "this address could not be looked up"
            ) from exc

        verdict = all_allowed(addresses)
        if not verdict.allowed:
            raise self._address_refusal(verdict.reason)
        # `all_allowed` refuses an empty set, so there is at least one.
        return addresses[0]

    @staticmethod
    def _address_refusal(reason: str | None) -> FetchRefused:
        """§14.2's closed reason vocabulary is carried as `reason`; the
        message stays static, so a refusal can never echo a resolved
        private address back to a user."""
        return FetchRefused(
            FetchRefusalKind.ADDRESS_FORBIDDEN,
            "this address is not allowed to be fetched",
            reason=reason,
        )

    # --- step 6 ------------------------------------------------------------

    async def _connect(self, ip: str, port: int, host: str, scheme: str) -> ConnectedStream:
        try:
            return await self._connector.connect(
                ip, port, server_hostname=host, use_tls=scheme == "https"
            )
        except asyncio.TimeoutError as exc:
            raise FetchRefused(FetchRefusalKind.TIMEOUT, "the connection timed out") from exc
        except OSError as exc:
            raise FetchRefused(FetchRefusalKind.TRANSPORT, "the connection failed") from exc

    # --- step 7 ------------------------------------------------------------

    async def _exchange(
        self,
        stream: ConnectedStream,
        *,
        host: str,
        port: int,
        scheme: str,
        target: str,
        max_body_bytes: int,
    ) -> tuple[int, dict[str, str], bytes, bool]:
        """One HTTP/1.1 request/response over an already-pinned stream.
        `Host:` carries the ORIGINAL hostname (with the port when it is
        not the scheme default) — the socket went to an IP, the request
        says who it believes it is talking to (§14.3)."""
        host_header = host if port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
        request = (
            f"GET {target} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"User-Agent: {self._user_agent}\r\n"
            "Accept: */*\r\n"
            "Accept-Encoding: identity\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("latin-1")

        reader = _BufferedReader(stream, self._read_timeout_s)
        try:
            await asyncio.wait_for(stream.send(request), timeout=self._read_timeout_s)
            head = await reader.read_until(b"\r\n\r\n", _MAX_HEADER_BYTES)
            status, headers = _parse_head(head)
            body, truncated = await _read_body(reader, headers, max_body_bytes)
        except _HeadTooLarge as exc:
            raise FetchRefused(
                FetchRefusalKind.TRANSPORT, "the response headers were too large to read"
            ) from exc
        except asyncio.TimeoutError as exc:
            raise FetchRefused(FetchRefusalKind.TIMEOUT, "the fetch timed out") from exc
        except (OSError, ValueError) as exc:
            raise FetchRefused(
                FetchRefusalKind.TRANSPORT, "the response could not be read"
            ) from exc
        return status, headers, body, truncated


def _parse_head(head: bytes) -> tuple[int, dict[str, str]]:
    """Status line + headers. Keys are lowercased and the FIRST occurrence
    of a repeated key wins — deterministic, and a second `Location:` can
    never override the one the redirect check already looked at. `latin-1`
    is the byte-preserving decode RFC 9110 field values are read with;
    nothing here is rendered to a user."""
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].upper().startswith("HTTP/"):
        raise ValueError("malformed status line")
    status = int(parts[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep:
            raise ValueError("malformed header line")
        key = name.strip().lower()
        if key not in headers:
            headers[key] = value.strip()
    return status, headers


async def _read_body(
    reader: _BufferedReader, headers: dict[str, str], max_body_bytes: int
) -> tuple[bytes, bool]:
    """The body, capped at `max_body_bytes` with `truncated` set when the
    origin had more to send (§14.10). The cap bounds the DECODED bytes:
    a chunked body is decoded as it is read, so chunk framing cannot be
    used to smuggle a larger document past the bound."""
    if "chunked" in headers.get("transfer-encoding", "").lower():
        return await _read_chunked(reader, max_body_bytes)

    declared = headers.get("content-length")
    limit = max_body_bytes + 1
    if declared is not None and declared.strip().isdigit():
        limit = min(int(declared), limit)
    data = await reader.read_up_to(limit)
    truncated = len(data) > max_body_bytes
    return data[:max_body_bytes], truncated


async def _read_chunked(reader: _BufferedReader, max_body_bytes: int) -> tuple[bytes, bool]:
    """Review defect D1. The chunk size on the wire is a number the ORIGIN
    chose, so it bounds nothing: reading `size` bytes and checking the cap
    afterwards hands a 20 MB declaration 20 MB of this process's memory
    before the cap is ever consulted. Each read is bounded by the
    allowance still remaining instead, and the loop stops the moment one
    byte past the cap has been decoded — enough to know the body was
    truncated, and not one byte more. The rest of the body is abandoned
    with the connection rather than drained."""
    budget = max_body_bytes + 1
    out = bytearray()
    while True:
        line = (await reader.read_until(b"\r\n", _CHUNK_LINE_MAX)).strip()
        size_token = line.split(b";", 1)[0].strip()
        size = int(size_token, 16)
        if size == 0:
            return bytes(out), False
        want = min(size, budget - len(out))
        chunk = await reader.read_up_to(want)
        if len(chunk) < want:
            raise ValueError("truncated chunk")
        out.extend(chunk)
        if len(out) >= budget:
            # Past the cap: stop without consuming the rest of this chunk
            # (or its trailing CRLF) — the connection is closed next.
            return bytes(out[:max_body_bytes]), True
        await reader.read_up_to(2)  # the chunk's trailing CRLF
