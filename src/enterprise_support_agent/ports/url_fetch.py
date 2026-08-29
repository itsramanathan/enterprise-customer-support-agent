"""`SafeHttpFetcher` port and its two egress seams (TASK-0014,
`docs/specs/phase2-contracts.md` §14.1-§14.5, ADR 0040: "One trusted
boundary, not a pure check + a separate connect").

*Plan mapping (§14's own preamble): the plan's "§11" and "ADR 0039" labels
are stale — this kernel's contract section is §14 and its decision record
is ADR 0040. TASK-0014 adds no migration.*

There is exactly **one** outbound-egress component. It resolves the host
through an injected `Resolver`, classifies every candidate address through
`knowledge/url/address_policy.py`, and only then opens the socket through
an injected `Connector` — to the address it approved. Naming a "is this
URL safe?" predicate that a caller could call and then connect
independently is forbidden by §14.1: the address that answered the check
and the address the socket reaches would then be two different lookups,
which is the DNS-rebinding defect itself.

**No runtime bypass.** The only seams are the two injected dependencies,
and the policy code path they run through is byte-for-byte the production
one. Nothing in a `SafeHttpFetcher` implementation may consult an env var,
a settings flag or a "skip policy" argument to reach the network
differently. The success path is proven by injecting a `Resolver` that
returns a public address and a `Connector` that connects to a local test
server; the refusal path by the adversarial address table and by the real
resolver against a loopback decoy.

Adapters: `adapters/knowledge/safe_http_fetcher.py` (the policy engine and
its `safe_http_fetcher_for` factory), `adapters/knowledge/
url_resolver_system.py` and `adapters/knowledge/url_connector_socket.py`
(the production seams). None of the three is imported by `api/main.py`/
`create_app()` — TASK-0015's crawl stage constructs the configured fetcher
via `safe_http_fetcher_for(settings)` once it claims a sync job, exactly
the way the worker constructs a `MalwareScanner` via `malware_scanner_for`
(`ports/malware_scanner.py`). Discovery (`tests/invariants/_discovery.py`'s
`provider_adapters` category) sees this port and its adapters structurally
without any of them being reachable from the API process."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

__all__ = [
    "FETCH_REFUSAL_KINDS",
    "ConnectedStream",
    "Connector",
    "CrawlPolicy",
    "FetchRefusalKind",
    "FetchRefused",
    "FetchResponse",
    "Resolver",
    "SafeHttpFetcher",
]


class FetchRefusalKind:
    """String constants, never `enum.Enum` — repo-wide discipline pinned by
    `tests/invariants`' `status_enums` category (`ports/malware_scanner.py`'s
    `ScanStatus` is the template).

    The first six mirror `knowledge/url/canonical.py`'s
    `CANONICALISATION_ERROR_KINDS` **1:1**, because §14.5's admission rules
    (scheme, userinfo, host, IDNA, port syntax) are enforced by the
    canonicaliser and a refusal must not be re-labelled on its way out of
    it. The rest are the fetcher's own decisions."""

    # 1:1 with CANONICALISATION_ERROR_KINDS (§14.5/§14.6).
    CONTROL_CHARACTER = "control_character"
    SCHEME = "scheme"
    USERINFO = "userinfo"
    HOST = "host"
    IDNA = "idna"
    PORT = "port"
    # The fetcher's own admission decisions (§14.4/§14.5).
    PORT_NOT_ALLOWED = "port_not_allowed"
    DOMAIN_NOT_ALLOWED = "domain_not_allowed"
    REDIRECT_NOT_ALLOWED = "redirect_not_allowed"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    # The address policy's verdict (§14.2), carrying its own closed reason.
    ADDRESS_FORBIDDEN = "address_forbidden"
    # Transport outcomes (§14.10's timeouts; anything the socket layer
    # raises).
    TIMEOUT = "timeout"
    TRANSPORT = "transport"


FETCH_REFUSAL_KINDS: frozenset[str] = frozenset(
    {
        FetchRefusalKind.CONTROL_CHARACTER,
        FetchRefusalKind.SCHEME,
        FetchRefusalKind.USERINFO,
        FetchRefusalKind.HOST,
        FetchRefusalKind.IDNA,
        FetchRefusalKind.PORT,
        FetchRefusalKind.PORT_NOT_ALLOWED,
        FetchRefusalKind.DOMAIN_NOT_ALLOWED,
        FetchRefusalKind.REDIRECT_NOT_ALLOWED,
        FetchRefusalKind.TOO_MANY_REDIRECTS,
        FetchRefusalKind.ADDRESS_FORBIDDEN,
        FetchRefusalKind.TIMEOUT,
        FetchRefusalKind.TRANSPORT,
    }
)


@dataclass(frozen=True)
class CrawlPolicy:
    """§14.9's `crawl_config` shape, fetch-relevant subset. TASK-0014
    consumes only these; persistence of the full shape and its validation
    at a route land in TASK-0016.

    `allowed_domains` — a host is admitted when it equals a listed domain
    or is a subdomain of one (`example.com` admits `a.example.com`, never
    `notexample.com`). Hosts are compared in canonical form (lowercased,
    IDNA-encoded, trailing dot stripped), so `example.com.` and
    `example.com` are one entry.
    `allowed_ports` — ports beyond the scheme defaults (80/443), which
    §14.5 makes implicitly allowed and which need not be listed here.
    `max_redirects` — §14.4's hop ceiling; the hop after the last one is
    refused rather than followed."""

    allowed_domains: tuple[str, ...]
    allowed_ports: tuple[int, ...] = field(default_factory=tuple)
    max_redirects: int = 5


@dataclass(frozen=True)
class FetchResponse:
    """`SafeHttpFetcher.fetch`'s return value.

    `final_url` — the canonical URL of the hop that produced this response
    (§14.6), which differs from the requested URL whenever a redirect was
    followed.
    `status` — the HTTP status of that final hop. A 3xx WITHOUT a
    `Location:` header is returned as a response, not followed.
    `headers` — response headers of the final hop, keys lowercased.
    `body` — at most `max_body_bytes` bytes, with any
    `Transfer-Encoding: chunked` framing already decoded.
    `truncated` — True iff the origin had more body to send than the cap
    allowed. Over the cap is a truncation here (§14.10), unlike a sitemap
    over the decompression cap, which §14.8 makes a refusal."""

    final_url: str
    status: int
    headers: Mapping[str, str]
    body: bytes
    truncated: bool


class FetchRefused(Exception):
    """Raised INSTEAD of returning a `FetchResponse` when policy refuses a
    URL — a refusal is not a response with a status. `kind` is always a
    member of `FETCH_REFUSAL_KINDS`; `reason` carries
    `address_policy.FORBIDDEN_REASONS`' member for an
    `address_forbidden` refusal and is `None` otherwise.

    The message must never echo the refused URL's userinfo or a resolved
    private address back to a user (§14.2's closed reason vocabulary is
    what a caller asserts against instead)."""

    def __init__(self, kind: str, message: str = "", *, reason: str | None = None) -> None:
        if kind not in FETCH_REFUSAL_KINDS:  # pragma: no cover - programming error
            raise ValueError(f"unknown FetchRefused kind: {kind!r}")
        self.kind = kind
        self.reason = reason
        super().__init__(message or f"fetch refused: {kind}")


class ConnectedStream(Protocol):
    """A connected byte stream, already pinned to an approved address and
    (for TLS) already handshaked against the ORIGINAL hostname. Method
    names are deliberately `send`/`receive`/`aclose` rather than
    `write`/`read`/`close`: this port sits alongside `ports/blob_store.py`'s
    writer, and a stream whose surface were a subset of that one's would
    make the two structurally indistinguishable to `_discovery.py`'s
    `provider_adapters` matcher."""

    async def send(self, data: bytes) -> None:
        """Writes `data` and flushes it."""
        ...

    async def receive(self, max_bytes: int) -> bytes:
        """Reads up to `max_bytes`; returns `b""` at end of stream."""
        ...

    async def aclose(self) -> None:
        """Closes the stream. Idempotent."""
        ...


class Resolver(Protocol):
    """Name -> address literals. The ONLY place a DNS lookup happens for a
    fetch: `SafeHttpFetcher` classifies what this returns and then hands
    ONE of those very values to `Connector.connect`, so there is no
    second lookup to disagree with the first."""

    async def resolve(self, host: str, port: int) -> tuple[str, ...]:
        """Returns every address `host` resolves to, as literals. An
        implementation that cannot resolve raises (`OSError` for the
        system resolver) rather than returning an empty tuple — but an
        empty tuple is itself safe: `all_allowed(())` refuses, because a
        set with no allowed member cannot have every member allowed."""
        ...


class Connector(Protocol):
    """Opens the socket to an address the policy already approved.

    `ip` is an address literal that MUST be an element of the tuple the
    `Resolver` just returned — never a hostname, never a re-resolution: an
    implementation that accepted a hostname would resolve it again inside
    the connection layer and the pin would be gone (§14.3).
    `server_hostname` is the ORIGINAL hostname, used for TLS SNI and
    certificate verification — pinning the address must not weaken
    certificate verification."""

    async def connect(
        self, ip: str, port: int, *, server_hostname: str, use_tls: bool
    ) -> ConnectedStream:
        """Returns a connected stream. An implementation that cannot
        connect raises (`OSError`/`ssl.SSLError`, mapped by the fetcher to
        `FetchRefused(kind="transport")`) rather than returning a null
        stream — a failed connection is not a stream."""
        ...


class SafeHttpFetcher(Protocol):
    """§14.1's one trusted boundary."""

    async def fetch(self, url: str, *, policy: CrawlPolicy, max_body_bytes: int) -> FetchResponse:
        """Fetches `url` under `policy`, following at most
        `policy.max_redirects` hops and re-running the WHOLE policy on each
        one. Raises `FetchRefused` for anything policy refuses; returns a
        `FetchResponse` otherwise — including for a 4xx/5xx, which is a
        response the origin chose to send, not a policy decision."""
        ...
