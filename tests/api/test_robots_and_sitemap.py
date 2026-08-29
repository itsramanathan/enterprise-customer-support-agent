"""robots.txt and sitemap proofs (TASK-0014.5, `docs/specs/
phase2-contracts.md` §14.7/§14.8). Every test drives `adapters/knowledge/
robots.py` and `adapters/knowledge/sitemap.py` against a FAKE
`SafeHttpFetcher` built from the `SafeHttpFetcher` Protocol
(`ports/url_fetch.py`) -- never a copy of `PolicyEnforcingHttpFetcher`'s
control flow (EXP-0008): `_FakeFetcher.fetch` branches on "is there a
canned response for this exact URL", the specification's own language,
and returns a 404 otherwise. No socket is opened anywhere in this file.

Every test is a plain `def test_...()` with `asyncio.run(...)` inside --
this repo has no pytest-asyncio (`tests/api/conftest.py`'s docstring)."""
from __future__ import annotations

import asyncio
import gzip
from collections.abc import Mapping

from enterprise_support_agent.adapters.knowledge.robots import (
    CRAWLER_USER_AGENT_TOKEN,
    RobotsCache,
)
from enterprise_support_agent.adapters.knowledge.safe_http_fetcher import crawl_user_agent
from enterprise_support_agent.adapters.knowledge.sitemap import (
    SitemapProblemKind,
    collect_sitemap_urls,
)
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.ports.url_fetch import CrawlPolicy, FetchRefused, FetchResponse

SECRET = "a" * 32


def _settings(**overrides: object) -> Settings:
    return Settings(session_secret=SECRET, knowledge_crawl_contact="ops@example.test", **overrides)  # type: ignore[arg-type]


class _FakeFetcher:
    """Double built from the `SafeHttpFetcher` Protocol: canned
    `FetchResponse`s (or a `FetchRefused` to raise) keyed by exact URL, a
    plain 404 for anything not listed. `user_agent` mirrors the ONE fixed
    string the real `PolicyEnforcingHttpFetcher` sends on every request
    it makes (baked in at construction, `safe_http_fetcher.py`'s
    `crawl_user_agent`) -- there is no per-call headers channel on
    `SafeHttpFetcher.fetch` for `robots.py` to set one through, so this
    double exposes the same fixed value a real fetcher would carry,
    rather than inventing a header argument the Protocol doesn't have."""

    def __init__(
        self,
        responses: Mapping[str, FetchResponse | FetchRefused] | None = None,
        *,
        user_agent: str = "EnterpriseSupportAgent-Crawler/1.0 (+ops@example.test)",
    ) -> None:
        self._responses = responses or {}
        self.user_agent = user_agent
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


def _response(status: int = 200, body: bytes = b"", headers: dict[str, str] | None = None) -> FetchResponse:
    return FetchResponse(final_url="", status=status, headers=headers or {}, body=body, truncated=False)


# --- robots.txt --------------------------------------------------------


def test_robots_is_fetched_with_the_fixed_user_agent() -> None:
    async def run() -> None:
        settings = _settings()
        expected_ua = crawl_user_agent(settings)
        fetcher = _FakeFetcher(
            {"https://host/robots.txt": _response(200, b"User-agent: *\nDisallow:\n")},
            user_agent=expected_ua,
        )
        cache = RobotsCache(fetcher, user_agent=expected_ua, policy=_policy())

        assert await cache.is_allowed("https://host/anything") is True
        assert fetcher.requests == ["https://host/robots.txt"]
        # The fake carries the SAME fixed UA a real fetcher would (built
        # from settings, not hardcoded) -- proving robots.py's fetch went
        # through the one fetcher instance that always sends it.
        assert fetcher.user_agent == expected_ua
        assert expected_ua == f"{CRAWLER_USER_AGENT_TOKEN}/1.0 (+ops@example.test)"

    asyncio.run(run())


def test_robots_is_cached_once_per_host_per_sync() -> None:
    async def run() -> None:
        fetcher = _FakeFetcher({"https://host/robots.txt": _response(200, b"User-agent: *\nDisallow:\n")})
        cache = RobotsCache(fetcher, user_agent="ua", policy=_policy())

        for path in ("/a", "/b", "/c"):
            assert await cache.is_allowed(f"https://host{path}") is True
        assert fetcher.requests == ["https://host/robots.txt"]

        # A second RobotsCache instance is a new sync -- it fetches again.
        cache2 = RobotsCache(fetcher, user_agent="ua", policy=_policy())
        assert await cache2.is_allowed("https://host/d") is True
        assert fetcher.requests == ["https://host/robots.txt", "https://host/robots.txt"]

        # Two concurrent rules_for calls for the same origin still
        # produce exactly one fetch.
        fetcher3 = _FakeFetcher({"https://host2/robots.txt": _response(200, b"User-agent: *\nDisallow:\n")})
        cache3 = RobotsCache(fetcher3, user_agent="ua", policy=_policy(allowed_domains=("host2",)))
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
        cache = RobotsCache(fetcher, user_agent="ua", policy=_policy())

        assert await cache.is_allowed("https://host/private/x") is False
        assert await cache.is_allowed("https://host/private/public/y") is True
        # No page fetch was ever attempted for the disallowed path -- the
        # fake only ever saw the robots.txt request.
        assert "https://host/private/x" not in fetcher.requests
        assert fetcher.requests == ["https://host/robots.txt"]

        # Fail-closed row: a 500 on robots.txt denies everything.
        fetcher2 = _FakeFetcher({"https://host2/robots.txt": _response(500, b"")})
        cache2 = RobotsCache(fetcher2, user_agent="ua", policy=_policy(allowed_domains=("host2",)))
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

        urls, problems = await collect_sitemap_urls(
            fetcher,
            "https://host/sitemap.xml.gz",
            policy=_policy(),
            max_depth=2,
            max_decompressed_bytes=1_000,  # deliberately tiny -- never mutates global settings
            max_urls=100,
        )

        assert urls == []
        assert any(p.kind == SitemapProblemKind.DECOMPRESSION_REFUSED for p in problems)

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
