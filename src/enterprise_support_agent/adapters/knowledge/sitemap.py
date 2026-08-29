"""Sitemap and sitemap-index parsing, through `SafeHttpFetcher` only
(TASK-0014.5, `docs/specs/phase2-contracts.md` §14.8, ADR 0040).

Recursion stops at `max_depth` (depth 0 is the seed sitemap); compressed
sitemaps are decompressed incrementally, refusing at
`max_decompressed_bytes` (`settings.knowledge_parse_max_decompressed_bytes`,
TASK-0012's cap, reused deliberately -- never a new knob for the same
class of gzip-bomb defect); `<loc>` entries outside `allowed_domains` are
dropped, including inside a `<sitemapindex>`. This module never imports
`httpx`, `socket`, `ssl` or `urllib.request`, and performs no DNS lookup
of its own -- `tests/invariants/test_outbound_fetch_single_egress.py` is
the mechanical proof. It implements no canonicalisation or address-policy
rule of its own: `resolve_relative`/`dedupe_by_canonical` do that work.

XML is parsed with `defusedxml` (external entities and entity expansion
forbidden by the library), belt-and-braces with `_parse_xml_safely`'s
own refusal of any document that declares a DOCTYPE or an entity BEFORE
it ever reaches the parser -- a sitemap, per the sitemaps.org schema,
never legitimately has either.

**Reported, resolved by the task owner (2026-08-29), not silently
taken:** `tests/invariants/test_knowledge_parser_isolation.py`'s
`test_parser_libraries_are_imported_only_in_the_child_entry_point` --
pre-existing (TASK-0012), outside this subtask's `owned_paths` -- AST-
scans ALL of `src/` and fails the build if `pypdf`/`docx`/`openpyxl`/
`bs4`/`defusedxml` is imported anywhere except `parser_sandbox.py`'s
isolated child. Flagged to the orchestrator rather than widened
unilaterally; the owner's decision was to use `defusedxml` here AND add
a second, narrowly-scoped exemption to that invariant covering
`defusedxml` alone (not the other four) for this module --
`_PARSER_LIBRARY_ALLOWED_MODULES` in the invariant test, with the
rationale recorded there: sitemap XML is small structural remote
content parsed in the worker, and `defusedxml` here is a hardening
layer, not a document parser reaching for the "full structural parse of
hostile bytes outside the isolated child" that invariant exists to
catch."""
from __future__ import annotations

import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring as _defused_fromstring

# Review defect 6: `_domain_admitted`/`_host_of` were duplicated in both
# this module and `robots.py`; `robots.py` keeps the one canonical copy
# and this module imports it, rather than the two drifting independently.
from enterprise_support_agent.adapters.knowledge.robots import _domain_admitted, _host_of
from enterprise_support_agent.knowledge.url.canonical import (
    CanonicalisationError,
    dedupe_by_canonical,
    resolve_relative,
)
from enterprise_support_agent.ports.url_fetch import CrawlPolicy, FetchRefused, SafeHttpFetcher

__all__ = [
    "SITEMAP_PROBLEM_KINDS",
    "SitemapProblem",
    "collect_sitemap_urls",
]

_SITEMAP_NS_LOCAL_INDEX = "sitemapindex"
_SITEMAP_NS_LOCAL_URLSET = "urlset"

# A response is treated as gzip-compressed if its URL ends `.gz`, or its
# (already-lowercased, per `FetchResponse.headers`) `Content-Encoding` or
# `Content-Type` says so.
_GZIP_CONTENT_TYPES = frozenset({"application/x-gzip", "application/gzip"})

# The raw HTTP fetch cap for a sitemap document. Deliberately bounded by
# the SAME decompression cap passed to `collect_sitemap_urls` -- an
# uncompressed sitemap larger than that is refused by truncation
# (`FetchResponse.truncated`, surfaced as malformed XML) exactly as
# consistently as a compressed one is refused by the incremental
# decompression check below.
_FETCH_BODY_CAP_FLOOR = 65_536

# Fed to the incremental gzip decompressor a chunk at a time, so the
# running output size is checked well before any single call could
# materialise the full expansion of a bomb.
_GZIP_FEED_CHUNK = 4_096


class SitemapProblemKind:
    """String constants, never `enum.Enum` (repo-wide `status_enums`
    discipline)."""

    CROSS_DOMAIN = "cross_domain"
    DEPTH_EXCEEDED = "depth_exceeded"
    DECOMPRESSION_REFUSED = "decompression_refused"
    FETCH_REFUSED = "fetch_refused"
    MALFORMED_XML = "malformed_xml"
    CANONICALISATION_FAILED = "canonicalisation_failed"
    # Review defects (2026-08-29): three additions.
    FETCH_BUDGET_EXCEEDED = "fetch_budget_exceeded"
    TRUNCATED_BODY = "truncated_body"
    EMPTY_LOC = "empty_loc"


SITEMAP_PROBLEM_KINDS: frozenset[str] = frozenset(
    {
        SitemapProblemKind.CROSS_DOMAIN,
        SitemapProblemKind.DEPTH_EXCEEDED,
        SitemapProblemKind.DECOMPRESSION_REFUSED,
        SitemapProblemKind.FETCH_REFUSED,
        SitemapProblemKind.MALFORMED_XML,
        SitemapProblemKind.CANONICALISATION_FAILED,
        SitemapProblemKind.FETCH_BUDGET_EXCEEDED,
        SitemapProblemKind.TRUNCATED_BODY,
        SitemapProblemKind.EMPTY_LOC,
    }
)


@dataclass(frozen=True)
class SitemapProblem:
    """One non-fatal defect encountered while collecting sitemap URLs.
    `kind` is always a member of `SITEMAP_PROBLEM_KINDS`. Per-page/per-
    sitemap failures never raise out of `collect_sitemap_urls` (plan
    §7: "per-page failures do not fail the snapshot") -- they accumulate
    here instead."""

    kind: str
    url: str
    detail: str = ""


def _canonicalise_absolute(url: str) -> str:
    """Canonicalises an already-absolute URL using only the exposed
    `resolve_relative` (this module implements no canonicalisation rule
    of its own): `urljoin(base, url)` returns `url` unchanged whenever
    `url` itself carries a scheme, so resolving a URL against itself is
    exactly `canonicalise(url)` without importing that name directly."""
    return resolve_relative(url, url)


def _looks_gzip(url: str, headers: dict[str, str]) -> bool:
    if url.endswith(".gz"):
        return True
    if "gzip" in headers.get("content-encoding", ""):
        return True
    return headers.get("content-type", "").split(";", 1)[0].strip() in _GZIP_CONTENT_TYPES


def _decompress_gzip_bounded(body: bytes, max_decompressed_bytes: int) -> bytes | None:
    """Incrementally inflates `body` (gzip container, `wbits=16 +
    MAX_WBITS`), feeding it a small chunk at a time and checking the
    running output size after every chunk -- never `gzip.decompress()`
    or `zlib.decompressobj().decompress(data)` with no `max_length` in
    one call, which would allocate the full expansion before any check
    ran. Returns `None` (refusal) the moment the running total would
    exceed `max_decompressed_bytes`, without ever holding more than
    `max_decompressed_bytes` of output at once."""
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    for start in range(0, len(body), _GZIP_FEED_CHUNK):
        chunk = body[start : start + _GZIP_FEED_CHUNK]
        try:
            piece = decompressor.decompress(chunk, max_decompressed_bytes + 1 - len(out))
        except zlib.error:
            return None
        out.extend(piece)
        if len(out) > max_decompressed_bytes:
            return None
        # `max_length` may have left bytes unconsumed; drain them too,
        # under the same remaining budget, before reading the next input
        # chunk.
        while decompressor.unconsumed_tail:
            piece = decompressor.decompress(decompressor.unconsumed_tail, max_decompressed_bytes + 1 - len(out))
            if not piece:
                break
            out.extend(piece)
            if len(out) > max_decompressed_bytes:
                return None
    try:
        out.extend(decompressor.flush())
    except zlib.error:
        return None
    if len(out) > max_decompressed_bytes:
        return None
    return bytes(out)


def _parse_xml_safely(data: bytes) -> ET.Element | None:
    """Decodes and parses `data` as XML with `defusedxml` (external
    entities and entity expansion forbidden by the library itself), AND
    -- belt and braces -- refuses anything that declares a DOCTYPE or an
    entity BEFORE handing it to the parser at all: a sitemap, per the
    sitemaps.org schema, never legitimately has either, so a document
    that does is refused outright rather than merely defended against.
    Returns `None` on any decode or parse failure, or on a document this
    module refuses; never raises."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        return None
    try:
        return _defused_fromstring(text)
    except (ET.ParseError, DefusedXmlException):
        return None


def _local_tag(element: ET.Element) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_locs(parent: ET.Element, child_local_name: str) -> list[str | None]:
    """`None` marks a `<loc>` element that IS present but empty or
    whitespace-only -- the caller records that as an `EMPTY_LOC` problem
    (review defect 6) rather than silently dropping it, the way this
    function used to. A child with no `<loc>` grandchild at all has
    nothing to report and is skipped, same as before."""
    locs: list[str | None] = []
    for child in parent:
        if _local_tag(child) != child_local_name:
            continue
        for grandchild in child:
            if _local_tag(grandchild) == "loc":
                text = (grandchild.text or "").strip()
                locs.append(text or None)
                break
    return locs


async def collect_sitemap_urls(
    fetcher: SafeHttpFetcher,
    sitemap_url: str,
    *,
    policy: CrawlPolicy,
    max_depth: int,
    max_decompressed_bytes: int,
    max_urls: int,
    max_fetches: int = 50,
) -> tuple[list[str], list[SitemapProblem]]:
    """Collects page URLs reachable from `sitemap_url`, recursing through
    at most `max_depth` levels of `<sitemapindex>`. Never raises: a
    malformed document, a refused fetch, an over-cap gzip payload, or a
    cross-domain entry all become a `SitemapProblem` and processing
    continues with whatever else there is.

    Review defect 1: `max_urls` only bounds the RETURNED list -- nothing
    previously bounded how many network fetches an index's fan-out could
    trigger (a `<sitemapindex>` with 500 `<sitemap>` children is 500
    fetches before `max_urls` ever applies). `max_fetches` (conservative
    default 50, a constructor/function argument here rather than a new
    `Settings` field -- `api/config.py` is `.4`'s, not this subtask's)
    bounds the number of CHILD sitemap fetches this call will make,
    shared across the whole recursion via one counter. The seed fetch
    itself is unconditional (it is the one URL the caller explicitly
    named, not part of the fan-out this budget defends against); once
    the budget is exhausted mid-loop, ONE `FETCH_BUDGET_EXCEEDED`
    problem is recorded for the next child that would have been fetched,
    and the loop stops there rather than recording one problem per
    remaining sibling."""
    problems: list[SitemapProblem] = []
    urls: list[str] = []
    visited: set[str] = set()
    fetch_count = 0

    async def _process(url: str, depth: int) -> None:
        nonlocal fetch_count
        if url in visited:
            return
        visited.add(url)

        host = _host_of(url)
        if not _domain_admitted(host, policy.allowed_domains):
            problems.append(SitemapProblem(kind=SitemapProblemKind.CROSS_DOMAIN, url=url))
            return

        try:
            response = await fetcher.fetch(
                url,
                policy=policy,
                max_body_bytes=max(max_decompressed_bytes, _FETCH_BODY_CAP_FLOOR),
            )
        except FetchRefused as exc:
            problems.append(SitemapProblem(kind=SitemapProblemKind.FETCH_REFUSED, url=url, detail=exc.kind))
            return

        if not (200 <= response.status < 300):
            problems.append(
                SitemapProblem(kind=SitemapProblemKind.FETCH_REFUSED, url=url, detail=f"status_{response.status}")
            )
            return

        # Review defect 6: check `truncated` explicitly rather than
        # relying on the eventual XML parse to fail on a document that
        # was cut off mid-stream -- a truncated body can still happen to
        # parse (e.g. a truncation that lands after a complete `<url>`
        # element but before `</urlset>` closes, which some parsers
        # accept as an implicit end); the origin's own signal is
        # authoritative and checked first.
        if response.truncated:
            problems.append(SitemapProblem(kind=SitemapProblemKind.TRUNCATED_BODY, url=url))
            return

        headers = {k.lower(): v for k, v in response.headers.items()}
        body = response.body
        if _looks_gzip(url, headers):
            decompressed = _decompress_gzip_bounded(body, max_decompressed_bytes)
            if decompressed is None:
                problems.append(SitemapProblem(kind=SitemapProblemKind.DECOMPRESSION_REFUSED, url=url))
                return
            body = decompressed
        elif len(body) > max_decompressed_bytes:
            problems.append(SitemapProblem(kind=SitemapProblemKind.DECOMPRESSION_REFUSED, url=url))
            return

        root = _parse_xml_safely(body)
        if root is None:
            problems.append(SitemapProblem(kind=SitemapProblemKind.MALFORMED_XML, url=url))
            return

        local = _local_tag(root)
        if local == _SITEMAP_NS_LOCAL_INDEX:
            for raw_loc in _child_locs(root, "sitemap"):
                if raw_loc is None:
                    problems.append(SitemapProblem(kind=SitemapProblemKind.EMPTY_LOC, url=url, detail="sitemap"))
                    continue
                try:
                    resolved = resolve_relative(url, raw_loc)
                except CanonicalisationError:
                    problems.append(
                        SitemapProblem(kind=SitemapProblemKind.CANONICALISATION_FAILED, url=raw_loc)
                    )
                    continue
                child_host = _host_of(resolved)
                if not _domain_admitted(child_host, policy.allowed_domains):
                    problems.append(SitemapProblem(kind=SitemapProblemKind.CROSS_DOMAIN, url=resolved))
                    continue
                next_depth = depth + 1
                if next_depth > max_depth:
                    problems.append(SitemapProblem(kind=SitemapProblemKind.DEPTH_EXCEEDED, url=resolved))
                    continue
                if fetch_count >= max_fetches:
                    problems.append(SitemapProblem(kind=SitemapProblemKind.FETCH_BUDGET_EXCEEDED, url=resolved))
                    break
                fetch_count += 1
                await _process(resolved, next_depth)
        elif local == _SITEMAP_NS_LOCAL_URLSET:
            for raw_loc in _child_locs(root, "url"):
                if raw_loc is None:
                    problems.append(SitemapProblem(kind=SitemapProblemKind.EMPTY_LOC, url=url, detail="url"))
                    continue
                try:
                    resolved = resolve_relative(url, raw_loc)
                except CanonicalisationError:
                    problems.append(
                        SitemapProblem(kind=SitemapProblemKind.CANONICALISATION_FAILED, url=raw_loc)
                    )
                    continue
                page_host = _host_of(resolved)
                if not _domain_admitted(page_host, policy.allowed_domains):
                    problems.append(SitemapProblem(kind=SitemapProblemKind.CROSS_DOMAIN, url=resolved))
                    continue
                urls.append(resolved)
        else:
            problems.append(SitemapProblem(kind=SitemapProblemKind.MALFORMED_XML, url=url))

    try:
        seed = _canonicalise_absolute(sitemap_url)
    except CanonicalisationError:
        return [], [SitemapProblem(kind=SitemapProblemKind.CANONICALISATION_FAILED, url=sitemap_url)]

    await _process(seed, 0)

    return dedupe_by_canonical(urls)[:max_urls], problems
