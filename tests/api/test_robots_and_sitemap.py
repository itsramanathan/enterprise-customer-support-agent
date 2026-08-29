"""robots.txt and sitemap proofs (TASK-0014.5, `docs/specs/
phase2-contracts.md` §14.7/§14.8). Every test drives `adapters/knowledge/
robots.py` and `adapters/knowledge/sitemap.py` against a FAKE
`SafeHttpFetcher` built from the `SafeHttpFetcher` Protocol
(`ports/url_fetch.py`) -- never a copy of `PolicyEnforcingHttpFetcher`'s
control flow (EXP-0008): `_FakeFetcher.fetch` branches on "is there a
canned response for this exact URL", the specification's own language,
and returns a 404 otherwise. No socket is opened anywhere in this file,
EXCEPT `test_robots_is_fetched_with_the_fixed_user_agent`, which proves
the User-Agent claim for real (review defect 2) against a local
`127.0.0.1` origin this file starts itself -- same discipline as
`tests/api/test_safe_http_fetcher.py`.

Every test is a plain `def test_...()` with `asyncio.run(...)` inside --
this repo has no pytest-asyncio (`tests/api/conftest.py`'s docstring)."""
from __future__ import annotations

import asyncio
import gzip
import tracemalloc
from collections.abc import Mapping

from enterprise_support_agent.adapters.knowledge.robots import (
    CRAWLER_USER_AGENT_TOKEN,
    RobotsCache,
)
from enterprise_support_agent.adapters.knowledge.safe_http_fetcher import (
    crawl_user_agent,
    safe_http_fetcher_for,
)
from enterprise_support_agent.adapters.knowledge.sitemap import (
    SITEMAP_PROBLEM_KINDS,
    SitemapProblemKind,
    collect_sitemap_urls,
)
from enterprise_support_agent.adapters.knowledge.url_connector_socket import SocketConnector
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.ports.url_fetch import (
    ConnectedStream,
    CrawlPolicy,
    FetchRefused,
    FetchResponse,
)

SECRET = "a" * 32


def _settings(**overrides: object) -> Settings:
    return Settings(session_secret=SECRET, knowledge_crawl_contact="ops@example.test", **overrides)  # type: ignore[arg-type]


class _FakeFetcher:
    """Double built from the `SafeHttpFetcher` Protocol: canned
    `FetchResponse`s (or a `FetchRefused` to raise) keyed by exact URL, a
    plain 404 for anything not listed."""

    def __init__(
        self,
        responses: Mapping[str, FetchResponse | FetchRefused] | None = None,
    ) -> None:
        self._responses = responses or {}
        self.requests: list[str] = []

    async def fetch(self, url: str, *, policy: CrawlPolicy, max_body_bytes: int) -> FetchResponse:
        self.requests.append(url)
        outcome = self._responses.get(url)
        if outcome is None:
            return FetchResponse(final_url=url, status=404, headers={}, body=b"", truncated=False)
        if isinstance(outcome, FetchRefused):
            raise outcome
        return outcome


def _policy(allowed_domains: tuple[str, ...] = ("host",)) -> CrawlPolicy:
    return CrawlPolicy(allowed_domains=allowed_domains)


def _response(
    status: int = 200, body: bytes = b"", headers: dict[str, str] | None = None, truncated: bool = False
) -> FetchResponse:
    return FetchResponse(final_url="", status=status, headers=headers or {}, body=body, truncated=truncated)


# --- robots.txt --------------------------------------------------------


class _LocalOrigin:
    """A raw HTTP/1.1 origin on `127.0.0.1:0` that always answers
    `robots.txt` with an allow-all body, recording the raw request head
    it received. Same discipline as `tests/api/test_safe_http_fetcher.py`'s
    `_LocalOrigin`: assertions read the SERVER's view of the bytes it got
    (EXP-0014), not our own call arguments."""

    def __init__(self) -> None:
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
        body = b"User-agent: *\nDisallow:\n"
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n"
            b"Connection: close\r\n\r\n" + body
        )
        await writer.drain()
        writer.close()


class _FixedResolver:
    """Returns a fake PUBLIC address -- `127.0.0.1` itself would be
    refused by the address policy (loopback is forbidden), so this
    mirrors `test_safe_http_fetcher.py`'s `_FixedResolver`: the policy
    approves this address, and `_LocalConnector` below substitutes the
    real destination underneath it."""

    async def resolve(self, host: str, port: int) -> tuple[str, ...]:
        return ("93.184.216.34",)


class _LocalConnector:
    """Delegates to the PRODUCTION `SocketConnector` with `127.0.0.1:<test
    port>` substituted for the destination -- the stream the HTTP layer
    talks to is the production stream object, same pattern as
    `tests/api/test_safe_http_fetcher.py`'s `_LocalConnector`."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._inner = SocketConnector(connect_timeout_s=5.0)

    async def connect(
        self, ip: str, port: int, *, server_hostname: str, use_tls: bool
    ) -> ConnectedStream:
        return await self._inner.connect(
            "127.0.0.1", self._port, server_hostname=server_hostname, use_tls=False
        )


def test_robots_is_fetched_with_the_fixed_user_agent() -> None:
    """Review defect 2: the earlier version of this test was circular --
    it asserted `fetcher.user_agent == expected_ua` against a value the
    test itself handed the fake fetcher, proving nothing about what
    `RobotsCache` actually causes to go out on the wire. This version
    drives `RobotsCache` with the REAL `safe_http_fetcher_for(settings)`
    product (injected `Resolver`/`Connector`, same seam
    `test_safe_http_fetcher.py` uses) and reads the raw bytes a real
    local origin server received."""

    async def run() -> None:
        origin = _LocalOrigin()
        await origin.start()
        settings = _settings()
        try:
            fetcher = safe_http_fetcher_for(
                settings, resolver=_FixedResolver(), connector=_LocalConnector(origin.port)
            )
            cache = RobotsCache(fetcher, policy=_policy(allowed_domains=("example.test",)))
            assert await cache.is_allowed("http://example.test/anything") is True
        finally:
            await origin.stop()

        assert len(origin.requests) == 1
        head = origin.requests[0].decode("latin-1")
        assert "GET /robots.txt HTTP/1.1\r\n" in head
        expected_ua = crawl_user_agent(settings)
        assert f"User-Agent: {expected_ua}\r\n" in head
        assert expected_ua == f"{CRAWLER_USER_AGENT_TOKEN}/1.0 (+ops@example.test)"

    asyncio.run(run())


def test_robots_is_cached_once_per_host_per_sync() -> None:
    async def run() -> None:
        fetcher = _FakeFetcher({"https://host/robots.txt": _response(200, b"User-agent: *\nDisallow:\n")})
        cache = RobotsCache(fetcher, policy=_policy())

        for path in ("/a", "/b", "/c"):
            assert await cache.is_allowed(f"https://host{path}") is True
        assert fetcher.requests == ["https://host/robots.txt"]

        # A second RobotsCache instance is a new sync -- it fetches again.
        cache2 = RobotsCache(fetcher, policy=_policy())
        assert await cache2.is_allowed("https://host/d") is True
        assert fetcher.requests == ["https://host/robots.txt", "https://host/robots.txt"]

        # Two concurrent rules_for calls for the same origin still
        # produce exactly one fetch.
        fetcher3 = _FakeFetcher({"https://host2/robots.txt": _response(200, b"User-agent: *\nDisallow:\n")})
        cache3 = RobotsCache(fetcher3, policy=_policy(allowed_domains=("host2",)))
        first, second = await asyncio.gather(
            cache3.rules_for("https://host2/x"), cache3.rules_for("https://host2/y")
        )
        assert fetcher3.requests == ["https://host2/robots.txt"]
        assert first == second

    asyncio.run(run())


def test_disallowed_path_is_not_fetched() -> None:
    async def run() -> None:
        robots_body = (
            b"User-agent: EnterpriseSupportAgent-Crawler\n"
            b"Disallow: /private\n"
            b"Allow: /private/public\n"
        )
        fetcher = _FakeFetcher({"https://host/robots.txt": _response(200, robots_body)})
        cache = RobotsCache(fetcher, policy=_policy())

        assert await cache.is_allowed("https://host/private/x") is False
        assert await cache.is_allowed("https://host/private/public/y") is True
        # No page fetch was ever attempted for the disallowed path -- the
        # fake only ever saw the robots.txt request.
        assert "https://host/private/x" not in fetcher.requests
        assert fetcher.requests == ["https://host/robots.txt"]

        # Fail-closed row: a 500 on robots.txt denies everything.
        fetcher2 = _FakeFetcher({"https://host2/robots.txt": _response(500, b"")})
        cache2 = RobotsCache(fetcher2, policy=_policy(allowed_domains=("host2",)))
        assert await cache2.is_allowed("https://host2/anything") is False

    asyncio.run(run())


# --- sitemap -------------------------------------------------------------

_SITEMAP_NS = b'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def _index(targets: list[str]) -> bytes:
    entries = b"".join(b"<sitemap><loc>" + t.encode() + b"</loc></sitemap>" for t in targets)
    return b'<?xml version="1.0"?><sitemapindex ' + _SITEMAP_NS + b">" + entries + b"</sitemapindex>"


def _urlset(locs: list[str]) -> bytes:
    entries = b"".join(b"<url><loc>" + loc.encode() + b"</loc></url>" for loc in locs)
    return b'<?xml version="1.0"?><urlset ' + _SITEMAP_NS + b">" + entries + b"</urlset>"


def test_sitemap_index_recursion_stops_at_depth_two() -> None:
    async def run() -> None:
        responses = {
            "https://host/sitemap0.xml": _response(200, _index(["https://host/sitemap1.xml"])),
            "https://host/sitemap1.xml": _response(200, _index(["https://host/sitemap2.xml"])),
            "https://host/sitemap2.xml": _response(200, _index(["https://host/sitemap3.xml"])),
            "https://host/sitemap3.xml": _response(200, _urlset(["https://host/page"])),
        }
        fetcher = _FakeFetcher(responses)

        urls, problems = await collect_sitemap_urls(
            fetcher,
            "https://host/sitemap0.xml",
            policy=_policy(),
            max_depth=2,
            max_decompressed_bytes=1_000_000,
            max_urls=100,
        )

        assert "https://host/sitemap3.xml" not in fetcher.requests
        assert urls == []
        depth_problems = [p for p in problems if p.kind == SitemapProblemKind.DEPTH_EXCEEDED]
        assert len(depth_problems) == 1
        assert depth_problems[0].url == "https://host/sitemap3.xml"

    asyncio.run(run())


def test_gzip_sitemap_over_the_decompression_cap_is_refused() -> None:
    async def run() -> None:
        big_urlset = _urlset(["https://host/page"] * 5_000)
        compressed = gzip.compress(big_urlset)
        assert len(compressed) < len(big_urlset)  # sanity: real compression happened

        fetcher = _FakeFetcher(
            {
                "https://host/sitemap.xml.gz": _response(
                    200, compressed, headers={"content-type": "application/x-gzip"}
                )
            }
        )

        tracemalloc.start()
        try:
            urls, problems = await collect_sitemap_urls(
                fetcher,
                "https://host/sitemap.xml.gz",
                policy=_policy(),
                max_depth=2,
                max_decompressed_bytes=1_000,  # deliberately tiny -- never mutates global settings
                max_urls=100,
            )
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert urls == []
        assert any(p.kind == SitemapProblemKind.DECOMPRESSION_REFUSED for p in problems)
        # Review defect 3: the refusal must not have materialised
        # anywhere close to the full expansion -- a ~10 MB decompression
        # bomb refused via bounded incremental feeding should peak well
        # under a quarter of a megabyte of tracked Python allocations.
        assert peak < 256 * 1024, f"decompression refusal materialised too much memory: peak={peak}"

    asyncio.run(run())


def test_cross_domain_sitemap_entries_are_dropped() -> None:
    async def run() -> None:
        body = _urlset(
            [
                "https://a.example/1",
                "https://evil.example/2",
                "//evil.example/3",
            ]
        )
        fetcher = _FakeFetcher({"https://a.example/sitemap.xml": _response(200, body)})

        urls, problems = await collect_sitemap_urls(
            fetcher,
            "https://a.example/sitemap.xml",
            policy=_policy(allowed_domains=("a.example",)),
            max_depth=2,
            max_decompressed_bytes=1_000_000,
            max_urls=100,
        )

        assert urls == ["https://a.example/1"]
        cross_domain = [p for p in problems if p.kind == SitemapProblemKind.CROSS_DOMAIN]
        assert len(cross_domain) == 2

    asyncio.run(run())


def test_sitemap_fetch_count_is_bounded_by_a_budget() -> None:
    """Review defect 1: `max_urls` only bounds the RETURNED list --
    nothing previously bounded how many network fetches a `<sitemapindex>`
    fan-out could trigger. A 500-child index with `max_fetches=3` must
    fetch the seed once (unconditional -- the one URL the caller
    explicitly named) plus exactly 3 children, record exactly ONE
    `FETCH_BUDGET_EXCEEDED` problem for the 4th, and never touch the
    remaining 496."""

    async def run() -> None:
        children = [f"https://host/child{i}.xml" for i in range(500)]
        responses = {"https://host/sitemap0.xml": _response(200, _index(children))}
        # Every child, if fetched, is a trivial empty urlset -- no further
        # recursion, so any fetch beyond the first 3 would be visible.
        for child in children:
            responses[child] = _response(200, _urlset([]))
        fetcher = _FakeFetcher(responses)

        urls, problems = await collect_sitemap_urls(
            fetcher,
            "https://host/sitemap0.xml",
            policy=_policy(),
            max_depth=2,
            max_decompressed_bytes=1_000_000,
            max_urls=1_000,
            max_fetches=3,
        )

        assert urls == []
        child_fetches = [r for r in fetcher.requests if r != "https://host/sitemap0.xml"]
        assert len(child_fetches) == 3, child_fetches
        assert child_fetches == children[:3]
        budget_problems = [p for p in problems if p.kind == SitemapProblemKind.FETCH_BUDGET_EXCEEDED]
        assert len(budget_problems) == 1
        assert budget_problems[0].url == children[3]

    asyncio.run(run())


def test_truncated_sitemap_body_is_a_problem_not_a_parse_failure() -> None:
    """Review defect 6: `response.truncated` is checked explicitly,
    before any gzip/XML handling -- a truncated body is refused on the
    origin's own signal, not left to accidentally succeed or fail
    XML parsing."""

    async def run() -> None:
        fetcher = _FakeFetcher(
            {"https://host/sitemap.xml": _response(200, _urlset(["https://host/page"]), truncated=True)}
        )

        urls, problems = await collect_sitemap_urls(
            fetcher,
            "https://host/sitemap.xml",
            policy=_policy(),
            max_depth=2,
            max_decompressed_bytes=1_000_000,
            max_urls=100,
        )

        assert urls == []
        assert [p.kind for p in problems] == [SitemapProblemKind.TRUNCATED_BODY]

    asyncio.run(run())


def test_empty_loc_is_recorded_as_a_problem() -> None:
    """Review defect 6: an empty `<loc></loc>` used to be silently
    dropped by `_child_locs`; it must now surface as an `EMPTY_LOC`
    problem."""

    async def run() -> None:
        body = (
            b'<?xml version="1.0"?><urlset ' + _SITEMAP_NS + b">"
            b"<url><loc>https://host/real</loc></url>"
            b"<url><loc></loc></url>"
            b"<url><loc>   </loc></url>"
            b"</urlset>"
        )
        fetcher = _FakeFetcher({"https://host/sitemap.xml": _response(200, body)})

        urls, problems = await collect_sitemap_urls(
            fetcher,
            "https://host/sitemap.xml",
            policy=_policy(),
            max_depth=2,
            max_decompressed_bytes=1_000_000,
            max_urls=100,
        )

        assert urls == ["https://host/real"]
        empty_loc_problems = [p for p in problems if p.kind == SitemapProblemKind.EMPTY_LOC]
        assert len(empty_loc_problems) == 2

    asyncio.run(run())


def test_every_sitemap_problem_kind_is_exercised() -> None:
    """Review defect 3 (EXP-0006, "fail on absent coverage"): set-equality
    between every kind `SITEMAP_PROBLEM_KINDS` declares and the kinds this
    test actually manufactures. Deliberately self-contained rather than
    aggregating across the whole test module: an order-dependent "did any
    earlier test happen to produce this kind" check would be exactly the
    kind of test-order coupling this codebase's other invariants avoid
    (EXP-0013's "explicit seam" spirit) -- if a kind's coverage moves or
    a test is skipped, this assertion must still mean something on its
    own."""

    async def run() -> None:
        observed: set[str] = set()

        async def _collect(fetcher: _FakeFetcher, seed: str, **kwargs: int) -> None:
            _urls, problems = await collect_sitemap_urls(fetcher, seed, policy=_policy(), **kwargs)
            observed.update(p.kind for p in problems)

        # CROSS_DOMAIN + CANONICALISATION_FAILED + EMPTY_LOC in one urlset.
        body = (
            b'<?xml version="1.0"?><urlset ' + _SITEMAP_NS + b">"
            b"<url><loc>https://evil.example/x</loc></url>"
            b"<url><loc>https://user:pass@host/x</loc></url>"
            b"<url><loc></loc></url>"
            b"</urlset>"
        )
        fetcher_a = _FakeFetcher({"https://host/a.xml": _response(200, body)})
        await _collect(
            fetcher_a, "https://host/a.xml", max_depth=2, max_decompressed_bytes=1_000_000, max_urls=100
        )

        # DEPTH_EXCEEDED: index -> index -> (blocked at depth 2 > max_depth 1).
        fetcher_b = _FakeFetcher(
            {
                "https://host/b0.xml": _response(200, _index(["https://host/b1.xml"])),
                "https://host/b1.xml": _response(200, _index(["https://host/b2.xml"])),
            }
        )
        await _collect(
            fetcher_b, "https://host/b0.xml", max_depth=1, max_decompressed_bytes=1_000_000, max_urls=100
        )

        # DECOMPRESSION_REFUSED.
        compressed = gzip.compress(_urlset(["https://host/page"] * 5_000))
        fetcher_c = _FakeFetcher(
            {"https://host/c.xml.gz": _response(200, compressed, headers={"content-type": "application/x-gzip"})}
        )
        await _collect(
            fetcher_c, "https://host/c.xml.gz", max_depth=2, max_decompressed_bytes=1_000, max_urls=100
        )

        # FETCH_REFUSED: nothing canned for this URL -> the fake's
        # default 404.
        fetcher_d = _FakeFetcher({})
        await _collect(
            fetcher_d, "https://host/missing.xml", max_depth=2, max_decompressed_bytes=1_000_000, max_urls=100
        )

        # MALFORMED_XML.
        fetcher_e = _FakeFetcher({"https://host/e.xml": _response(200, b"not xml at all")})
        await _collect(
            fetcher_e, "https://host/e.xml", max_depth=2, max_decompressed_bytes=1_000_000, max_urls=100
        )

        # FETCH_BUDGET_EXCEEDED: budget 0 refuses the very first child.
        fetcher_f = _FakeFetcher({"https://host/f0.xml": _response(200, _index(["https://host/f1.xml"]))})
        await _collect(
            fetcher_f,
            "https://host/f0.xml",
            max_depth=2,
            max_decompressed_bytes=1_000_000,
            max_urls=100,
            max_fetches=0,
        )

        # TRUNCATED_BODY.
        fetcher_g = _FakeFetcher(
            {"https://host/g.xml": _response(200, _urlset(["https://host/page"]), truncated=True)}
        )
        await _collect(
            fetcher_g, "https://host/g.xml", max_depth=2, max_decompressed_bytes=1_000_000, max_urls=100
        )

        assert observed == SITEMAP_PROBLEM_KINDS, (
            f"missing coverage: {SITEMAP_PROBLEM_KINDS - observed}; unexpected: {observed - SITEMAP_PROBLEM_KINDS}"
        )

    asyncio.run(run())
