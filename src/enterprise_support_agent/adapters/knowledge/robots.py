"""robots.txt evaluation, through `SafeHttpFetcher` only (TASK-0014.5,
`docs/specs/phase2-contracts.md` §14.7, ADR 0040).

`robots.txt` is a URL the tenant's configuration named, so it gets the
SAME policy as any other fetch — there is no "just fetch robots
directly" shortcut here. This module never imports `httpx`, `socket`,
`ssl` or `urllib.request`, and performs no DNS lookup of its own;
`tests/invariants/test_outbound_fetch_single_egress.py` is the
mechanical proof.

`respect_robots` is always true (§14.7, §8.1: "revision 1's per-source
override is withdrawn"). There is no flag anywhere in this module to
turn evaluation off.

**Reported, accepted by the task owner (2026-08-29):** `SafeHttpFetcher.
fetch` (`ports/url_fetch.py`, frozen by `.4`) takes no per-call headers
argument — there is no channel here to attach a request header per
fetch. This is not a gap `robots.py` works around: the production
fetcher (`safe_http_fetcher_for`) is constructed ONCE per sync with a
single, fixed `User-Agent` built from `crawl_user_agent(settings)`
(`adapters/knowledge/safe_http_fetcher.py`) and sends that same header
on every request it makes — the robots.txt fetch included,
automatically, because it goes through the very same fetcher instance
as every page fetch. The owner accepted this UA-baked-into-the-fetcher
posture as final: `RobotsCache` takes no `user_agent` constructor
argument (a dead parameter, since there was never anywhere to send it
from here)."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field

from enterprise_support_agent.knowledge.url.canonical import CanonicalisationError, resolve_relative
from enterprise_support_agent.ports.url_fetch import CrawlPolicy, FetchRefused, SafeHttpFetcher

__all__ = [
    "CRAWLER_USER_AGENT_TOKEN",
    "ROBOTS_MAX_BODY_BYTES",
    "RobotsCache",
    "RobotsRules",
]

# The token matched against `User-agent:` group headers in robots.txt.
# No version, no contact -- that is the full `User-Agent` header value
# the fetcher itself sends (see the module docstring), a different
# string used for a different purpose.
CRAWLER_USER_AGENT_TOKEN = "EnterpriseSupportAgent-Crawler"

# A robots.txt body over this is truncated at read and parsed as far as
# it goes (brief: "Fetch outcomes").
ROBOTS_MAX_BODY_BYTES = 512 * 1024

# HTTP statuses that mean "no robots.txt restricts anything" (absent).
_ALLOW_ALL_STATUSES = frozenset({404, 410})


@dataclass(frozen=True)
class RobotsRules:
    """The evaluated result for one origin. `allow`/`disallow` hold the
    RAW rule paths of the selected group, in file order -- matching
    itself (longest-prefix-wins, `Allow` breaks a tie) happens in
    `RobotsCache.is_allowed`, not here, so the same parsed rules can be
    re-evaluated against many paths without re-fetching or re-parsing.
    `sitemaps` is canonicalised and already has cross-domain entries
    dropped (§14.8's cross-domain rule applies to `Sitemap:` lines too --
    "not a licence to leave `allowed_domains`"). `fetched` is False
    whenever robots.txt was absent (404/410) or the fetch errored --
    True only for an actually-parsed 2xx body."""

    allow: tuple[str, ...]
    disallow: tuple[str, ...]
    crawl_delay: float | None
    sitemaps: tuple[str, ...]
    fetched: bool


_ALLOW_ALL = RobotsRules(allow=(), disallow=(), crawl_delay=None, sitemaps=(), fetched=False)


def _deny_all() -> RobotsRules:
    # "Disallow: /" matches every path a fetch could ever ask for
    # (every canonical path starts with "/"), so representing fail-closed
    # this way needs no separate code path through `_rule_matches` below.
    return RobotsRules(allow=(), disallow=("/",), crawl_delay=None, sitemaps=(), fetched=False)


# Shared with `adapters/knowledge/sitemap.py` (review defect 6: was
# duplicated in both modules; `sitemap.py` imports these two directly
# from here rather than re-declaring them -- this is the one canonical
# copy).
def _domain_admitted(host: str, allowed_domains: tuple[str, ...]) -> bool:
    """Whether `host` equals a listed domain or is a subdomain of one --
    the exact semantics `CrawlPolicy.allowed_domains` documents
    (`ports/url_fetch.py`). Hosts reaching this function are already in
    canonical form (lowercased, IDNA-encoded, trailing dot stripped) by
    `resolve_relative`, so a plain suffix comparison is sufficient; this
    is config-shape matching, not a canonicalisation or address-policy
    rule, so it does not belong in `knowledge/url/`."""
    host = host.lower()
    for domain in allowed_domains:
        domain = domain.lower()
        if host == domain or host.endswith("." + domain):
            return True
    return False


def _host_of(canonical_url: str) -> str:
    without_scheme = canonical_url.split("://", 1)[1]
    authority = without_scheme.split("/", 1)[0]
    if authority.startswith("["):
        return authority[: authority.index("]") + 1]
    return authority.split(":", 1)[0]


def _origin_of(canonical_url: str) -> tuple[str, str, int]:
    """(scheme, host, port) cache key for `canonical_url`, which MUST
    already be canonical (callers pass canonical URLs throughout this
    codebase, per `.2`'s contract)."""
    scheme = canonical_url.split("://", 1)[0]
    without_scheme = canonical_url.split("://", 1)[1]
    authority = without_scheme.split("/", 1)[0]
    if authority.startswith("["):
        host = authority[: authority.index("]") + 1]
        rest = authority[authority.index("]") + 1 :]
        port_str = rest[1:] if rest.startswith(":") else ""
    else:
        host, _, port_str = authority.partition(":")
    port = int(port_str) if port_str else (443 if scheme == "https" else 80)
    return scheme, host, port


def _compile_rule(rule_path: str) -> re.Pattern[str]:
    """Compile one `Allow`/`Disallow` rule path into a prefix-matching
    regex. `*` is a wildcard; a trailing `$` anchors the match to the end
    of the path instead of allowing anything after it."""
    anchored = rule_path.endswith("$")
    core = rule_path[:-1] if anchored else rule_path
    parts = core.split("*")
    escaped = ".*".join(re.escape(part) for part in parts)
    if anchored:
        escaped += "$"
    return re.compile("^" + escaped)


def _rule_matches(rule_path: str, path: str) -> bool:
    if not rule_path:
        # An empty Disallow: means allow-all for that group; an empty
        # Allow: matches nothing (there is no path shorter than "").
        return False
    return _compile_rule(rule_path).match(path) is not None


def _is_allowed_by(rules: RobotsRules, path: str) -> bool:
    """Longest matching path prefix wins; on a tie, `Allow` beats
    `Disallow`. No match at all => allowed. Each candidate is scored as
    `(len(rule_path), is_allow)` so that Python's tuple ordering does
    both comparisons at once: a longer prefix always wins, and among
    equal-length prefixes `True > False` makes `Allow` win the tie."""
    best: tuple[int, bool] | None = None
    for rule_path in rules.disallow:
        if rule_path and _rule_matches(rule_path, path):
            candidate = (len(rule_path), False)
            if best is None or candidate >= best:
                best = candidate
    for rule_path in rules.allow:
        if rule_path and _rule_matches(rule_path, path):
            candidate = (len(rule_path), True)
            if best is None or candidate >= best:
                best = candidate
    return True if best is None else best[1]


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    allow: list[str] = field(default_factory=list)
    disallow: list[str] = field(default_factory=list)
    crawl_delay: float | None = None


def _agent_matches(declared: str, token: str) -> bool:
    if declared == "*":
        return True
    return token.lower().startswith(declared.lower())


def _parse_robots_txt(text: str) -> tuple[RobotsRules, list[str]]:
    """Parses `text` for `CRAWLER_USER_AGENT_TOKEN`'s group (most
    specific match wins: an exact match beats `*`; if neither is
    present, everything is allowed) plus the file's `Sitemap:` lines
    (which apply regardless of group, per the robots convention).
    Returns (rules, raw_sitemap_urls) -- raw because the caller
    canonicalises and cross-domain-filters them, which needs `policy`
    this function does not have."""
    groups: list[_Group] = []
    current: _Group | None = None
    # Whether `current` has already collected a rule line -- a run of
    # consecutive `User-agent:` lines shares ONE group; the first
    # `Allow`/`Disallow`/`Crawl-delay` after that run closes it, so the
    # next `User-agent:` line starts a fresh group (the standard robots
    # stanza grammar).
    current_has_rule = False
    raw_sitemaps: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field_name, _, value = line.partition(":")
        field_name = field_name.strip().lower()
        value = value.strip()

        if field_name == "user-agent":
            if current is None or current_has_rule:
                current = _Group()
                groups.append(current)
                current_has_rule = False
            current.agents.append(value)
        elif field_name == "disallow":
            if current is not None:
                current.disallow.append(value)
                current_has_rule = True
        elif field_name == "allow":
            if current is not None:
                current.allow.append(value)
                current_has_rule = True
        elif field_name == "crawl-delay":
            if current is not None:
                try:
                    current.crawl_delay = float(value)
                except ValueError:
                    pass
                current_has_rule = True
        elif field_name == "sitemap":
            if value:
                raw_sitemaps.append(value)

    best_group: _Group | None = None
    best_specificity = -1
    for group in groups:
        for agent in group.agents:
            if not _agent_matches(agent, CRAWLER_USER_AGENT_TOKEN):
                continue
            specificity = len(agent) if agent != "*" else 0
            if specificity > best_specificity:
                best_specificity = specificity
                best_group = group

    if best_group is None:
        return RobotsRules(allow=(), disallow=(), crawl_delay=None, sitemaps=(), fetched=True), raw_sitemaps

    return (
        RobotsRules(
            allow=tuple(best_group.allow),
            disallow=tuple(best_group.disallow),
            crawl_delay=best_group.crawl_delay,
            sitemaps=(),
            fetched=True,
        ),
        raw_sitemaps,
    )


class RobotsCache:
    """One instance per sync -- NOT a process-global (EXP-0013: "cached
    per host for the sync" is a scope, expressed as this instance's
    lifetime, never a module dict, `lru_cache`, or TTL). The caller
    (TASK-0015's crawl stage) constructs one per sync and drops it."""

    def __init__(self, fetcher: SafeHttpFetcher, *, policy: CrawlPolicy) -> None:
        self._fetcher = fetcher
        self._policy = policy
        self._cache: dict[tuple[str, str, int], RobotsRules] = {}
        self._locks: dict[tuple[str, str, int], asyncio.Lock] = {}

    async def rules_for(self, url: str) -> RobotsRules:
        origin = _origin_of(url)
        if origin in self._cache:
            return self._cache[origin]

        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:
            # Re-check: a concurrent caller may have populated it while
            # this one waited for the lock.
            if origin in self._cache:
                return self._cache[origin]
            rules = await self._fetch_rules(origin)
            self._cache[origin] = rules
            return rules

    async def _fetch_rules(self, origin: tuple[str, str, int]) -> RobotsRules:
        scheme, host, port = origin
        default_port = 443 if scheme == "https" else 80
        authority = host if port == default_port else f"{host}:{port}"
        robots_url = f"{scheme}://{authority}/robots.txt"

        try:
            response = await self._fetcher.fetch(
                robots_url, policy=self._policy, max_body_bytes=ROBOTS_MAX_BODY_BYTES
            )
        except FetchRefused:
            return _deny_all()

        if response.status in _ALLOW_ALL_STATUSES:
            return _ALLOW_ALL
        if not (200 <= response.status < 300):
            # Any other 4xx and any 5xx: fail closed (brief: "Fetch
            # outcomes").
            return _deny_all()

        try:
            text = response.body.decode("utf-8", errors="replace")
        except LookupError:  # pragma: no cover - "utf-8" always exists
            text = ""

        rules, raw_sitemaps = _parse_robots_txt(text)
        sitemaps: list[str] = []
        for raw in raw_sitemaps:
            try:
                canonical = resolve_relative(robots_url, raw)
            except CanonicalisationError:
                continue
            if _domain_admitted(_host_of(canonical), self._policy.allowed_domains):
                sitemaps.append(canonical)

        return RobotsRules(
            allow=rules.allow,
            disallow=rules.disallow,
            crawl_delay=rules.crawl_delay,
            sitemaps=tuple(sitemaps),
            fetched=True,
        )

    async def is_allowed(self, url: str) -> bool:
        rules = await self.rules_for(url)
        path = url.split("://", 1)[1]
        path = "/" + path.split("/", 1)[1] if "/" in path else "/"
        return _is_allowed_by(rules, path)
