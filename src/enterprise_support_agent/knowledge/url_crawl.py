"""`run_source_sync` — turns a claimed `source_sync` job into a snapshot
(TASK-0015, `docs/specs/phase2-contracts.md` §15.3/§15.8, ADR 0042).

*Plan mapping: `docs/phase2-remaining-plan.md` §7 labels this amendment
"§12" and names ADR "0039"; both are stale. The contract section is §15,
the decision record is ADR 0042, and the migration is
`0011_knowledge_pages`.*

**This module opens no socket and makes no DNS lookup.** Every fetch goes
through TASK-0014's `SafeHttpFetcher` (`ports/url_fetch.py`), which is
the single trusted egress boundary; a second place that decided "may I
fetch this?" is the defect §14.1 exists to prevent, so there is no
address check, no allowlist and no URL predicate of its own here.
`tests/invariants/test_outbound_fetch_single_egress.py` enforces that
statically, and this module is deliberately absent from its exemption
lists.

**`content_sha256` is over the SANITIZED EXTRACTED TEXT, never the raw
bytes** (§15.3, and §1's "Sanitize before persist": "`content_sha256` is
over sanitized text so the hash can never leak a raw value either").
Hashing bytes would defeat reuse entirely on any real site: a page
carrying a render timestamp, a CSRF token or a rotating ad slot produces
different bytes on every request while its readable content is
unchanged, so every page would look changed on every nightly sync, be
re-chunked and re-embedded, and — per §15.3's binding reason — silently
change its retrieval behaviour each night.

Pipeline, per page (§15.3, and the subtask brief's "crawl loop"):

    robots (cached per host for this sync)
      -> SafeHttpFetcher.fetch, up to KNOWLEDGE_CRAWL_PAGE_ATTEMPTS
      -> parser sandbox (a child process, TASK-0012 — never in-process)
      -> sanitizer -> content_sha256
      -> reuse by reference, or a new page version + chunks + embeddings

Failure policy (§15.8) is the part most worth stating plainly: **a
per-page failure never fails the snapshot.** A page that exhausts its
attempts keeps its previous page version in the new snapshot if it has
one, and is reported in `progress.page_failures`. The snapshot fails only
on the three conditions §15.8 admits — the seed fetch failed, every
attempted page failed, or the wall clock ran out — each of which raises
its own `CrawlFailedError` subclass from
`adapters/knowledge/errors.py`, classified there BY TYPE so the claimed
row's `error` is a translated sentence and never `str(exc)`.

`fetcher`, `now` and `sleep` are injected with production defaults
(EXP-0013): the pipeline hands over `safe_http_fetcher_for(settings)` and
a real clock, tests hand over a fake fetcher, a frozen clock and a
recording sleep. **There is no env flag that changes which fetcher is
used** — the seam is the parameter, and the policy path behind it is
byte-for-byte the production one either way.

Signature note (reported to the orchestrator 2026-08-30, not drifted
silently): the subtask overview §3b froze `run_source_sync(job, *,
repository, settings, fetcher, now)`. That cannot be implemented as
written. `IngestionJobRow` alone carries neither the tenancy columns
`upsert_page`/`activate_version` require (they live on `ClaimedJob`, which
is what the claim path actually returns) nor a `lease_owner`, without
which every lease-guarded write is unguarded. The chunking/embedding
collaborators are likewise passed in rather than constructed here, for
the same reason `run_claimed_job` takes them: the host owns provider
selection. `CRAWL_FAILURE_KINDS`, `PageOutcome` and `CrawlResult` are
exactly as frozen.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from enterprise_support_agent.adapters.knowledge.errors import (
    CRAWL_FAILURE_KINDS,
    CrawlActivationLostError,
    CrawlAllPagesFailedError,
    CrawlDeadlineExceededError,
    CrawlFailedError,
    CrawlSeedFetchFailedError,
    IngestionFailureKind,
    translate,
)
from enterprise_support_agent.adapters.knowledge.robots import RobotsCache
from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize
from enterprise_support_agent.adapters.knowledge.sitemap import collect_sitemap_urls
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import (
    ClaimedJob,
    KnowledgeSourceRow,
    PageRow,
    PageVersionRow,
    SourceSyncStateRow,
    SourceVersionRow,
)
from enterprise_support_agent.domain.knowledge import ChunkingOptions
from enterprise_support_agent.knowledge.url.canonical import (
    CanonicalisationError,
    canonicalise,
    dedupe_by_canonical,
)
from enterprise_support_agent.ports.knowledge_ingestion import ChunkingStrategy, EmbeddingProvider
from enterprise_support_agent.ports.url_fetch import (
    CrawlPolicy,
    FetchRefusalKind,
    FetchRefused,
    SafeHttpFetcher,
)

__all__ = [
    "CRAWL_FAILURE_KINDS",
    "CrawlResult",
    "PageOutcome",
    "PageStatus",
    "run_source_sync",
]

logger = logging.getLogger("enterprise_support_agent.knowledge.url_crawl")


class PageStatus:
    """String constants, never `enum.Enum` — repo-wide discipline pinned by
    `tests/invariants`' `status_enums` category
    (`ports/malware_scanner.py`'s `ScanStatus` is the template)."""

    NEW = "new"
    REUSED = "reused"
    FAILED = "failed"


# The ONLY `FetchRefused.kind`s that are retried. §15.8: "A `FetchRefused`
# is a policy decision, not a transient error, and is never retried; only
# transport and timeout kinds are." Retrying a policy refusal would turn
# one SSRF probe into three and would bury the refusal inside what then
# looks like a timeout — the refusal's whole value is that it happened
# once, immediately, and said why.
_RETRYABLE_REFUSAL_KINDS: frozenset[str] = frozenset(
    {FetchRefusalKind.TIMEOUT, FetchRefusalKind.TRANSPORT}
)

# Exponential backoff between a page's attempts: attempt n waits
# `_BACKOFF_BASE_SECONDS * 2 ** (n - 1)`. A module-level pacing constant,
# not a config knob — §15.10 names no Settings field for it, and the same
# "internal IO/batching constant" precedent `blob_store_local.py`'s
# `READ_CHUNK_BYTES` and `sitemap.py`'s `max_fetches` already set applies.
# What IS configurable is how many attempts happen at all
# (`KNOWLEDGE_CRAWL_PAGE_ATTEMPTS`).
_BACKOFF_BASE_SECONDS = 1.0

# The three of `CRAWL_FAILURE_KINDS` that describe ONE PAGE. Only these
# appear in `progress.page_failures`.
#
# The other three (`seed_fetch_failed`, `all_pages_failed`,
# `crawl_deadline_exceeded`) describe the SNAPSHOT and are reported on
# the job row's own `error`, by `translate`. `crawl_deadline_exceeded` is
# the one that can reach a `PageOutcome` at all — pages not started
# before the cap carry it — and listing those under `page_failures` would
# tell a builder that forty individual pages failed when what actually
# happened is that the run ran out of time once.
_PAGE_FAILURE_KINDS: frozenset[str] = frozenset(
    {
        IngestionFailureKind.PAGE_FETCH_FAILED,
        IngestionFailureKind.PAGE_PARSE_FAILED,
        IngestionFailureKind.PAGE_TOO_LARGE,
    }
)

# EVERY crawled page is handed to the parser as HTML. This is a
# deliberate simplification, not a place the origin's `Content-Type` got
# lost: §15 and the subtask brief both define the crawl's parse step as
# "HTML -> text", and a crawl that dispatched on the header would be
# choosing a parser from a value the REMOTE ORIGIN controls — the same
# class of decision §14 spends its whole length taking away from remote
# origins.
#
# What happens to a non-HTML page is therefore fail-closed, not silent:
# `parser_policy.check_policy` rejects a PDF or an OOXML payload
# presented as `text/html` on its magic bytes (content_type_mismatch),
# `_extract_text` returns `None`, and the page is recorded as
# `page_parse_failed` and carried forward on its previous version. If a
# later task wants PDFs in a crawl, that is a contract change with its
# own proof, not a header check added here.
_DEFAULT_PAGE_MIME = "text/html"


@dataclass(frozen=True)
class PageOutcome:
    """What happened to ONE page in one crawl. `status` is a `PageStatus`
    member; `error_kind` is a member of `CRAWL_FAILURE_KINDS` when
    `status == PageStatus.FAILED` and `None` otherwise.

    Deliberately carries no exception, no message and no address — this
    value is what `progress.page_failures` is rendered from, and §15.8
    forbids a raw exception string or a resolved IP ever reaching it. The
    type not being ABLE to hold one is a stronger guarantee than a call
    site remembering not to pass one."""

    canonical_url: str
    status: str
    http_status: int | None
    content_sha256: str | None
    error_kind: str | None


@dataclass(frozen=True)
class CrawlResult:
    """One crawl's whole answer. `reused` and `fetched` are the two halves
    of §15.3 (reused by reference vs. re-embedded), counted separately
    because "the corpus did not change" and "nothing was crawled" are very
    different states that a single total would conflate."""

    source_version_id: uuid.UUID
    pages: tuple[PageOutcome, ...]
    reused: int
    fetched: int
    failures: tuple[PageOutcome, ...]


class _RepositoryForCrawl(Protocol):
    """The exact subset of `api.repository.WorkspaceAgentRepository` a
    crawl calls — narrow and structural, the same discipline
    `ingestion_pipeline.py`'s `_RepositoryForPipeline` and
    `ingestion_runner.py`'s `_RepositoryForIngestion` already use. Every
    method here is TASK-0015.2's; this module adds no SQL of its own,
    which is the split the subtask fence exists to enforce."""

    async def get_source(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> KnowledgeSourceRow | None: ...

    async def append_source_version(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        content: str,
        qa: list[dict[str, str]] | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> SourceVersionRow | None: ...

    async def get_source_sync_state(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> SourceSyncStateRow | None: ...

    async def get_active_page_version(
        self, source_id: uuid.UUID, *, canonical_url: str
    ) -> PageVersionRow | None: ...

    async def upsert_page(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        canonical_url: str,
        now: datetime,
    ) -> PageRow: ...

    async def insert_page_version(
        self,
        page_id: uuid.UUID,
        *,
        fetched_at: datetime,
        http_status: int,
        content_sha256: str,
        content: str,
        byte_size: int,
    ) -> PageVersionRow: ...

    async def add_snapshot_member(
        self, source_version_id: uuid.UUID, page_version_id: uuid.UUID, *, ordinal: int
    ) -> None: ...

    async def copy_chunks_by_reference(
        self, source_version_id: uuid.UUID, page_version_id: uuid.UUID
    ) -> int: ...

    async def stage_page_chunks(
        self,
        source_version_id: uuid.UUID,
        page_version_id: uuid.UUID,
        chunks: list[tuple[str, list[float]]],
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> int: ...

    async def record_job_progress(
        self, job_id: uuid.UUID, *, progress: dict[str, Any], lease_owner: str
    ) -> bool: ...

    async def activate_version(
        self,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        version_id: uuid.UUID,
        *,
        expected_previous: uuid.UUID | None,
        actor_user_id: uuid.UUID,
        request_id: str,
        job_id: uuid.UUID,
        lease_owner: str,
    ) -> bool: ...

    async def tombstone_pages_absent_from(
        self, source_id: uuid.UUID, source_version_id: uuid.UUID, *, now: datetime
    ) -> int: ...

    async def record_sync_outcome(
        self,
        source_id: uuid.UUID,
        *,
        now: datetime,
        ok: bool,
        error: str | None,
        schedule_hours: int,
    ) -> None: ...


def _host_of(canonical_url: str) -> str:
    """Authority of an already-canonical URL. Purely structural string
    work on a value `canonicalise` has already validated — not a policy
    decision, and never a name lookup."""
    authority = canonical_url.split("://", 1)[1].split("/", 1)[0]
    return authority.rsplit("@", 1)[-1]


def _policy_from(config: dict[str, Any], seed_urls: Sequence[str], settings: Settings) -> CrawlPolicy:
    """§14.9's `crawl_config` -> TASK-0014's fetch-relevant subset.
    `allowed_domains` "defaults to the hosts of seed_urls" (§14.9), which
    is computed here rather than left empty: an empty tuple admits
    nothing, so a source whose config omits the field would refuse its own
    seeds."""
    declared = [str(d) for d in config.get("allowed_domains") or []]
    domains = declared or [_host_of(u) for u in seed_urls]
    ports = tuple(int(p) for p in config.get("allowed_ports") or [])
    return CrawlPolicy(
        allowed_domains=tuple(dict.fromkeys(domains)),
        allowed_ports=ports,
        max_redirects=settings.knowledge_crawl_max_redirects,
    )


def _canonical_or_none(raw: str) -> str | None:
    try:
        return canonicalise(raw)
    except CanonicalisationError:
        return None


async def _build_frontier(
    config: dict[str, Any],
    *,
    fetcher: SafeHttpFetcher,
    policy: CrawlPolicy,
    robots: RobotsCache,
    settings: Settings,
    max_pages: int,
) -> tuple[list[str], list[str]]:
    """Returns `(seeds, frontier)`, both canonical and deduped, with
    `frontier` bounded by `max_pages`.

    The frontier is seeds + sitemap entries, and nothing else. There is
    deliberately **no link extraction**: §15 and the subtask brief define
    the crawl's reach as `seed_urls` plus sitemaps, and a crawler that
    also followed `<a href>` would reach pages an operator never listed
    while still calling itself bounded by `crawl_config`. `max_depth` is
    therefore the SITEMAP INDEX recursion depth — the only depth this
    frontier has.

    Sitemaps come from two places, both already domain-filtered by the
    modules that produce them: `crawl_config.sitemap_urls`, and the
    `Sitemap:` lines of each seed host's robots.txt (`RobotsCache` drops
    cross-domain ones). Seeds always come FIRST in the returned frontier,
    so a `max_pages` smaller than the sitemap can never crowd out the URLs
    the operator explicitly named."""
    seeds = [u for u in (_canonical_or_none(str(s)) for s in config.get("seed_urls") or []) if u is not None]
    seeds = dedupe_by_canonical(seeds)

    sitemap_urls = [
        u for u in (_canonical_or_none(str(s)) for s in config.get("sitemap_urls") or []) if u is not None
    ]
    for seed in seeds:
        rules = await robots.rules_for(seed)
        sitemap_urls.extend(rules.sitemaps)

    max_depth = int(config.get("max_depth") or 0)
    discovered: list[str] = []
    for sitemap_url in dedupe_by_canonical(sitemap_urls):
        if len(discovered) >= max_pages:
            break
        found, problems = await collect_sitemap_urls(
            fetcher,
            sitemap_url,
            policy=policy,
            max_depth=max_depth,
            max_decompressed_bytes=settings.knowledge_parse_max_decompressed_bytes,
            max_urls=max_pages,
        )
        if problems:
            # Sitemap problems are NOT page failures: nothing was
            # promised about a sitemap, and §15.8's closed vocabulary has
            # no member for one. Logged with the problem KIND only (never
            # a URL's userinfo, never a resolved address) and otherwise
            # ignored — a site with a broken sitemap still syncs from its
            # seeds.
            logger.info(
                "sitemap problems while building the crawl frontier: %s",
                sorted({problem.kind for problem in problems}),
            )
        discovered.extend(found)

    frontier = dedupe_by_canonical([*seeds, *discovered])[:max_pages]
    return seeds, frontier


def _refusal_failure_kind(kind: str) -> str:
    """Every `FetchRefused` becomes the same per-page kind. §15.8's
    vocabulary has one member for a page that could not be fetched, and
    that is the point: the precise refusal kind stays on the exception
    for logs and tests, while what reaches `progress.page_failures` — and
    therefore a builder's screen — says only that the page could not be
    fetched. A vocabulary that distinguished `address_forbidden` from
    `transport` there would tell a caller whether the address they
    supplied resolved into a private range, which is exactly the network
    information §14.2 withholds."""
    return IngestionFailureKind.PAGE_FETCH_FAILED


@dataclass
class _FetchedPage:
    final_url: str
    status: int
    body: bytes


async def _fetch_with_retries(
    fetcher: SafeHttpFetcher,
    url: str,
    *,
    policy: CrawlPolicy,
    settings: Settings,
    sleep: Callable[[float], Awaitable[None]],
) -> _FetchedPage | str:
    """Returns a `_FetchedPage`, or a `CRAWL_FAILURE_KINDS` member.

    Attempts are bounded by `KNOWLEDGE_CRAWL_PAGE_ATTEMPTS`, with
    `_BACKOFF_BASE_SECONDS * 2 ** (n - 1)` between them — and ONLY for the
    two transport-shaped refusal kinds (`_RETRYABLE_REFUSAL_KINDS`). A
    policy refusal returns on its first attempt, having slept not at all.

    A non-2xx is a response the origin chose to send, not a policy
    decision, so it is not retried either: a 404 is not going to become a
    200 in one second, and a 500 retried three times is three times the
    load on a site already in trouble."""
    attempts = settings.knowledge_crawl_page_attempts
    for attempt in range(1, attempts + 1):
        try:
            response = await fetcher.fetch(
                url, policy=policy, max_body_bytes=settings.knowledge_crawl_max_body_bytes
            )
        except FetchRefused as exc:
            if exc.kind in _RETRYABLE_REFUSAL_KINDS and attempt < attempts:
                await sleep(_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))
                continue
            return _refusal_failure_kind(exc.kind)

        if not 200 <= response.status < 300:
            return IngestionFailureKind.PAGE_FETCH_FAILED
        if response.truncated:
            # §14.10 makes an over-cap body a truncation rather than a
            # refusal, and a truncated document is not the page: parsing
            # half a document would persist half a page's text under a
            # hash that claims to describe the whole of it.
            return IngestionFailureKind.PAGE_TOO_LARGE
        return _FetchedPage(final_url=response.final_url, status=response.status, body=response.body)

    # Unreachable: the loop either returns or continues, and the last
    # iteration cannot continue (`attempt < attempts` is false).
    return IngestionFailureKind.PAGE_FETCH_FAILED  # pragma: no cover


async def _extract_text(body: bytes, mime_type: str, settings: Settings) -> str | None:
    """Raw bytes -> sanitized text, or `None` when the page yielded
    nothing usable.

    `parse_in_child` runs the parse in a SEPARATE PROCESS (TASK-0012,
    §13.3): crawled bytes are the most hostile input this system takes,
    and nothing here parses them in the worker. It is a blocking call (it
    `Process.join()`s), so it goes through `asyncio.to_thread` — the same
    call shape `file_processing.py` already uses, and the reason the
    crawl's concurrency and the worker's lease heartbeat both keep
    running while a page is parsed."""
    from enterprise_support_agent.adapters.knowledge.parser_sandbox import (
        ParseError,
        parse_in_child,
    )

    parsed = await asyncio.to_thread(
        parse_in_child,
        body,
        mime_type,
        timeout_s=settings.knowledge_parse_timeout_s,
        memory_mb=settings.knowledge_parse_memory_mb,
        max_chars=settings.knowledge_parse_max_chars,
        max_pages=settings.knowledge_parse_max_pages,
        max_decompressed_bytes=settings.knowledge_parse_max_decompressed_bytes,
        memory_enforcement=settings.knowledge_parse_memory_enforcement,
    )
    if isinstance(parsed, ParseError):
        return None
    text = sanitize(parsed)
    return text or None


async def run_source_sync(
    job: ClaimedJob,
    *,
    repository: _RepositoryForCrawl,
    settings: Settings,
    fetcher: SafeHttpFetcher,
    embedding_provider: EmbeddingProvider,
    chunker: ChunkingStrategy,
    chunk_options: ChunkingOptions,
    lease_owner: str,
    now: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> CrawlResult | None:
    """Runs one claimed `source_sync` row to a snapshot (§15.3/§15.8).

    Returns a `CrawlResult` on success, having activated the new snapshot
    through the EXISTING compare-and-swap and recorded the sync outcome.
    Raises a `CrawlFailedError` subclass on each of §15.8's three
    snapshot-level failures; the caller (`run_claimed_job`'s single
    `except Exception`) turns that into the claimed row's translated
    terminal state.

    The lease is checked ONCE, after the crawl loop, at the
    `record_job_progress` write — not before each page. That is a
    deliberate accepted limitation, not an oversight: a worker whose
    lease expired mid-crawl keeps fetching and keeps writing page
    versions and membership rows until the gather finishes. Those writes
    are harmless by construction — a page version is immutable and
    `knowledge_page_versions` rows are never deleted (§15.2), and
    membership rows belong to a `SourceVersion` that will never activate
    because the CAS is guarded — so the worst case is orphaned rows no
    query can reach, which §15.2 already commits this schema to holding.
    What must NOT happen is the unguarded `record_sync_outcome` write,
    and that is exactly what the single check gates. Per-page lease
    checks would add a round trip per page to prevent writes that cost
    nothing.

    Returns `None` — writing nothing further and raising nothing — when
    the LEASE IS LOST, which `record_job_progress` reports by returning
    `False`. That is not a failure to report: a job whose lease expired
    belongs to a recovering claimant now, and the correct behaviour is to
    go quiet (INV-KNOW-0003, and the same shape `_run_rescan` and
    `_run_file_train_prestage` already use for a lost lease). It matters
    here more than elsewhere because `record_sync_outcome` is scoped to
    the SOURCE and carries no lease guard, so a stale worker that kept
    going would overwrite the new claimant's schedule.

    `record_sync_outcome` is written on BOTH paths before returning or
    raising — a sync that failed still has to be rescheduled, and §15.9
    puts the whole of that arithmetic inside that one method so the worker
    and the route cannot disagree about it."""
    row = job.job
    request_id = row.request_id or str(row.id)
    actor_user_id = row.requested_by
    if actor_user_id is None:  # pragma: no cover - the pipeline's actor guard runs first
        raise ValueError(f"source_sync job {row.id} has no requested_by")
    workspace_id = job.workspace_id
    agent_id = job.agent_id
    if workspace_id is None or agent_id is None:  # pragma: no cover - a source_sync always names a source
        raise ValueError(f"source_sync job {row.id} carries no tenancy")

    source = await repository.get_source(workspace_id, agent_id, row.source_id)
    if source is None:
        raise ValueError(f"no such source {row.source_id}")
    if source.source_type != "url":
        # §15.7's due set is url-only and `enqueue_agent_syncs` fans out
        # to url sources only, so this is unreachable by construction —
        # kept because removing a fail-closed guard on the grounds that
        # every current caller satisfies it is how the next caller gets
        # to crawl a file source.
        raise ValueError(f"source {row.source_id} is not a url source (source_type={source.source_type!r})")

    config: dict[str, Any] = source.crawl_config or {}

    # `schedule_hours` is read off the COLUMN (migration 0011's
    # `knowledge_sources.schedule_hours`, surfaced by
    # `get_source_sync_state`), never off `crawl_config`. §14.9 lists a
    # `schedule_hours` key in the crawl_config shape too, and the two
    # could disagree; the column is what §15.7's due set and §15.9's
    # backoff both operate on, so it is the one that decides. There is
    # deliberately no fallback literal: `record_sync_outcome` computes
    # `now + schedule_hours` on success, and a baked-in default here
    # would silently reschedule a 168-hour source to something else.
    sync_state = await repository.get_source_sync_state(workspace_id, agent_id, source.id)
    if sync_state is None:  # pragma: no cover - get_source above already proved visibility
        raise ValueError(f"no sync state for source {source.id}")
    schedule_hours = sync_state.schedule_hours

    # Read BEFORE any mutation — this is exactly the CAS's
    # `expected_previous` (§2/§15.3): the version that was active when
    # this run started, not whatever is active by the time
    # `activate_version`'s own transaction runs.
    expected_previous = source.active_version_id

    started_at = now()
    deadline = started_at.timestamp() + settings.knowledge_crawl_wall_clock_s

    async def _fail(exc: CrawlFailedError, kind: str, outcomes: Sequence[PageOutcome]) -> None:
        """Persist what happened and then RAISE `exc` — or RETURN, having
        written nothing further, when the lease is gone.

        `error` is a TRANSLATED code (§15.8/§15.9,
        `tests/invariants/test_job_errors_are_translated.py`), never
        `str(exc)`.

        The two exits are why this raises rather than handing the
        exception back to its caller: every call site is `await _fail(...)`
        followed by `return None`, so "the lease was lost" is the only way
        control ever returns from it, and a caller cannot accidentally
        keep going after either outcome."""
        if not await repository.record_job_progress(
            row.id, progress=_progress_payload(outcomes), lease_owner=lease_owner
        ):
            logger.warning(
                "source_sync job %s lost its lease before its failure was recorded — abandoning, "
                "writing nothing further (record_sync_outcome is source-scoped and unguarded, so "
                "writing it here would clobber the recovering claimant's schedule)",
                row.id,
                extra={"request_id": request_id},
            )
            return
        await repository.record_sync_outcome(
            source.id,
            now=now(),
            ok=False,
            error=translate(kind, request_id),  # type: ignore[arg-type]
            schedule_hours=schedule_hours,
        )
        raise exc

    max_pages = min(int(config.get("max_pages") or settings.knowledge_crawl_max_pages), settings.knowledge_crawl_max_pages)
    seed_urls = [u for u in (_canonical_or_none(str(s)) for s in config.get("seed_urls") or []) if u is not None]
    if not seed_urls:
        await _fail(
            CrawlSeedFetchFailedError(f"source {source.id} has no usable seed_urls"),
            IngestionFailureKind.SEED_FETCH_FAILED,
            (),
        )
        return None

    policy = _policy_from(config, seed_urls, settings)
    # ONE `RobotsCache` per sync, never a process-global (EXP-0013, and
    # that class's own docstring): "cached per host for the sync" is a
    # SCOPE, expressed as this object's lifetime.
    robots = RobotsCache(fetcher, policy=policy)
    seeds, frontier = await _build_frontier(
        config, fetcher=fetcher, policy=policy, robots=robots, settings=settings, max_pages=max_pages
    )

    version = await repository.append_source_version(
        workspace_id,
        agent_id,
        source.id,
        # A URL `SourceVersion` is a SNAPSHOT, not a body: §15.1 is
        # explicit that it "stores no concatenated content". The empty
        # string is the accurate value, not a placeholder — what the
        # snapshot holds is its membership set.
        content="",
        qa=None,
        actor_user_id=actor_user_id,
        reason=None,
        request_id=request_id,
    )
    if version is None:  # pragma: no cover - get_source above already proved the source exists
        raise ValueError(f"no such source {source.id}")

    global_semaphore = asyncio.Semaphore(settings.knowledge_crawl_concurrency)
    per_host_semaphores: dict[str, asyncio.Semaphore] = {}
    per_host_lock = asyncio.Lock()

    async def _semaphore_for(host: str) -> asyncio.Semaphore:
        async with per_host_lock:
            existing = per_host_semaphores.get(host)
            if existing is None:
                existing = asyncio.Semaphore(settings.knowledge_crawl_per_host)
                per_host_semaphores[host] = existing
            return existing

    deadline_hit = False

    # Page IDENTITIES already placed in this snapshot by a page that
    # fetched cleanly. Keyed by page id rather than by url because one
    # page has many urls: the frontier is deduped by REQUEST url
    # (`dedupe_by_canonical`), a snapshot is keyed by the FINAL url the
    # fetcher answers with (§14.6), and a carried-forward page is known
    # only by the url that failed. Sitemaps routinely list `/a` and `/a/`,
    # or a `www.` and a bare host, that resolve to one page.
    #
    # Migration 0011's composite primary key forbids the same PAGE
    # VERSION twice in one snapshot, which is weaker than what §15.1
    # means: two DIFFERENT versions of one page satisfy that key and
    # would both feed retrieval. This set is what actually enforces "one
    # version of a page per snapshot".
    #
    # Guarded by its own lock rather than relying on the semaphores:
    # `KNOWLEDGE_CRAWL_PER_HOST` may exceed 1, so two requests that
    # resolve to one page really can be in flight together, and the
    # check-then-add would race exactly when it matters.
    claimed_page_ids: set[uuid.UUID] = set()
    claimed_lock = asyncio.Lock()

    def _failed(url: str, kind: str) -> PageOutcome:
        """A per-page failure, recorded and nothing more.

        Carrying the page's previous version forward is deliberately NOT
        done here — see the phase-2 pass after the gather for why it
        cannot be done while the crawl is still running.
        """
        return PageOutcome(
            canonical_url=url, status=PageStatus.FAILED, http_status=None, content_sha256=None, error_kind=kind
        )

    async def _process(url: str, ordinal: int) -> PageOutcome:
        nonlocal deadline_hit
        host = _host_of(url)
        semaphore = await _semaphore_for(host)
        async with global_semaphore, semaphore:
            if now().timestamp() >= deadline:
                # The cap is checked here, at the moment a page would
                # start, rather than by cancelling work already in
                # flight. Cancelling an in-flight fetch buys nothing —
                # the snapshot has already failed and will never be
                # activated — while a half-torn-down TLS read is a
                # strictly worse thing to leave behind than a completed
                # one. What the check does guarantee is that no NEW
                # request goes out after the deadline.
                deadline_hit = True
                return PageOutcome(
                    canonical_url=url,
                    status=PageStatus.FAILED,
                    http_status=None,
                    content_sha256=None,
                    error_kind=IngestionFailureKind.CRAWL_DEADLINE_EXCEEDED,
                )

            if not await robots.is_allowed(url):
                # §14.7 makes robots unconditional (`respect_robots` is
                # not a field). A disallowed page is a page this crawler
                # may not fetch, which from the snapshot's point of view
                # is the same event as a page it could not fetch.
                return _failed(url, IngestionFailureKind.PAGE_FETCH_FAILED)

            fetched = await _fetch_with_retries(
                fetcher, url, policy=policy, settings=settings, sleep=sleep
            )
            if isinstance(fetched, str):
                return _failed(url, fetched)

            text = await _extract_text(fetched.body, _DEFAULT_PAGE_MIME, settings)
            if text is None:
                return _failed(url, IngestionFailureKind.PAGE_PARSE_FAILED)

            # THE hash (module docstring): over the sanitized extracted
            # text, never `fetched.body`.
            content_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
            canonical_url = fetched.final_url

            # Resolve the page IDENTITY first — `upsert_page` is
            # idempotent on (source_id, canonical_url) and writes nothing
            # but identity — so the claim below can be keyed on the page
            # rather than on any one of its urls.
            page = await repository.upsert_page(
                workspace_id, agent_id, source.id, canonical_url=canonical_url, now=now()
            )
            async with claimed_lock:
                if page.id in claimed_page_ids:
                    # Another frontier entry already redirected onto this
                    # page and placed it. Reported as REUSED with no
                    # further write: the page is in the snapshot exactly
                    # once, and counting it as a second fetch would
                    # overstate what actually changed.
                    return PageOutcome(
                        canonical_url=canonical_url,
                        status=PageStatus.REUSED,
                        http_status=fetched.status,
                        content_sha256=content_sha256,
                        error_kind=None,
                    )
                claimed_page_ids.add(page.id)

            existing = await repository.get_active_page_version(source.id, canonical_url=canonical_url)
            if existing is not None and existing.content_sha256 == content_sha256:
                # §15.3 REUSE: a membership row and a by-reference chunk
                # copy. No content row, no chunking, and — the property
                # that makes "unchanged content" mean "unchanged
                # retrieval behaviour" — no embedding call at all.
                await repository.add_snapshot_member(version.id, existing.id, ordinal=ordinal)
                await repository.copy_chunks_by_reference(version.id, existing.id)
                return PageOutcome(
                    canonical_url=canonical_url,
                    status=PageStatus.REUSED,
                    http_status=fetched.status,
                    content_sha256=content_sha256,
                    error_kind=None,
                )

            page_version = await repository.insert_page_version(
                page.id,
                fetched_at=now(),
                http_status=fetched.status,
                content_sha256=content_sha256,
                content=text,
                byte_size=len(fetched.body),
            )
            await repository.add_snapshot_member(version.id, page_version.id, ordinal=ordinal)

            chunk_texts = chunker.chunk(text, chunk_options)
            if chunk_texts:
                embeddings = await embedding_provider.embed(chunk_texts)
                await repository.stage_page_chunks(
                    version.id,
                    page_version.id,
                    list(zip(chunk_texts, embeddings)),
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    source_id=source.id,
                )
            return PageOutcome(
                canonical_url=canonical_url,
                status=PageStatus.NEW,
                http_status=fetched.status,
                content_sha256=content_sha256,
                error_kind=None,
            )

    outcomes: list[PageOutcome] = list(
        await asyncio.gather(*(_process(url, ordinal) for ordinal, url in enumerate(frontier)))
    )

    # PHASE 2 — carry failed pages forward (§15.8: "A page whose fetch
    # fails keeps its PREVIOUS page version in the new snapshot, if it has
    # one"). §15.2's "a page version is never deleted" is what makes a
    # reference to an arbitrarily old version valid.
    #
    # Sequential, and AFTER every fetch has finished, for one reason: a
    # fresh fetch must beat a stale carry-forward. Done inline during the
    # crawl, a page that failed under one url would claim its identity
    # before another url redirecting onto the SAME page had finished
    # fetching it cleanly, and the snapshot would serve last week's copy
    # of a page that answered perfectly well this morning. Ordering the
    # two phases removes that race rather than trying to win it, and
    # there is nothing to gain by running this concurrently: it is two
    # writes per failed page and most crawls have none.
    #
    # BOTH writes matter. The membership row puts the page in the
    # snapshot; `copy_chunks_by_reference` is what makes it ANSWER.
    # `retrieve()` admits a chunk on `c.source_version_id =
    # s.active_version_id`, and chunk rows belong to a snapshot rather
    # than to a page version, so a membership row on its own carries the
    # page's identity into the new snapshot and none of its content —
    # the page would go silently unanswerable until it next fetched
    # cleanly, which is the exact opposite of what §15.8 promises.
    carry_forward_ordinal = len(frontier)
    for outcome in outcomes:
        if outcome.status != PageStatus.FAILED:
            continue
        previous = await repository.get_active_page_version(
            source.id, canonical_url=outcome.canonical_url
        )
        if previous is None:
            # Nothing to carry: a page that has never been in an active
            # snapshot is simply absent from this one.
            continue
        if previous.page_id in claimed_page_ids:
            # A sibling url already placed this page, with fresher
            # content. Leave it alone.
            continue
        claimed_page_ids.add(previous.page_id)
        await repository.add_snapshot_member(version.id, previous.id, ordinal=carry_forward_ordinal)
        await repository.copy_chunks_by_reference(version.id, previous.id)
        carry_forward_ordinal += 1

    seed_set = set(seeds)
    seed_outcomes = [o for o in outcomes if o.canonical_url in seed_set]
    failures = tuple(o for o in outcomes if o.status == PageStatus.FAILED)

    if deadline_hit or now().timestamp() >= deadline:
        # The partially built `SourceVersion` and its membership rows are
        # left in place, NOT deleted. They are invisible: §15.4 admits
        # only chunks whose page version is a member of the ACTIVE
        # snapshot, and this one never activates. Deleting them would
        # mean a delete path over `knowledge_source_version_pages` that
        # exists for no other reason, and §15.2's "a page version is
        # never deleted" already commits this schema to keeping content
        # that no snapshot serves.
        await _fail(
            CrawlDeadlineExceededError(f"crawl of source {source.id} exceeded its wall-clock cap"),
            IngestionFailureKind.CRAWL_DEADLINE_EXCEEDED,
            outcomes,
        )
        return None

    if outcomes and len(failures) == len(outcomes):
        # §15.8 conditions 1 and 2, and the ORDER of these two branches is
        # the whole of the distinction between them.
        #
        # The predicate for both is "every ATTEMPTED page failed" — never
        # "`max_pages` failures occurred". A three-page site with
        # `max_pages = 200` whose three pages all fail has failed
        # completely.
        #
        # WHICH of the two names it is decided by whether the frontier
        # ever got past its seeds. §15.8's gloss on condition 1 is "the
        # seed fetch fails (THERE IS NOTHING TO CRAWL)", and that
        # parenthesis is the test: a frontier that is exactly the seed
        # list means the seeds were all there ever was, so their failure
        # is a seed failure. A frontier that also holds sitemap-derived
        # pages had plenty to crawl and failed at all of it, which is
        # `all_pages_failed`.
        #
        # Checking "every seed failed" FIRST — the obvious reading —
        # would make `all_pages_failed` UNREACHABLE, because every page
        # failing implies every seed failing. That is not a hypothetical:
        # it is what the first implementation of this function did, and
        # `test_all_pages_failing_fails_the_snapshot` is what caught it.
        #
        # Note also what is NOT here: seeds failing while sitemap pages
        # succeed is an ordinary partial failure and the snapshot stands.
        # §15.8's tolerance rule does not carve out seeds, and a site
        # whose landing page 503s while its documentation pages answer
        # normally has not stopped being syncable.
        seed_only_frontier = len(frontier) == len(seed_outcomes)
        if seed_only_frontier:
            await _fail(
                CrawlSeedFetchFailedError(f"every seed of source {source.id} failed"),
                IngestionFailureKind.SEED_FETCH_FAILED,
                outcomes,
            )
            return None
        await _fail(
            CrawlAllPagesFailedError(f"every page of source {source.id} failed"),
            IngestionFailureKind.ALL_PAGES_FAILED,
            outcomes,
        )
        return None

    if not await repository.record_job_progress(
        row.id, progress=_progress_payload(outcomes), lease_owner=lease_owner
    ):
        logger.warning(
            "source_sync job %s lost its lease before the progress write — abandoning, "
            "writing nothing further",
            row.id,
            extra={"request_id": request_id},
        )
        return None

    activated = await repository.activate_version(
        workspace_id,
        source.id,
        version.id,
        expected_previous=expected_previous,
        actor_user_id=actor_user_id,
        request_id=request_id,
        job_id=row.id,
        lease_owner=lease_owner,
    )
    if not activated:
        await _fail(
            CrawlActivationLostError(f"activation of {version.id} lost the compare-and-swap"),
            IngestionFailureKind.ACTIVATION_LOST,
            outcomes,
        )
        return None

    # AFTER the CAS, never before: the tombstone flag describes what the
    # ACTIVE snapshot contains, and setting it against a snapshot that
    # then loses the race would mark live pages as gone. It is a UI hint
    # either way — §15.4 makes membership the sole authority on
    # retrievability and no query in the retrieval path reads this
    # column — which is exactly why it must never gate anything here.
    await repository.tombstone_pages_absent_from(source.id, version.id, now=now())

    await repository.record_sync_outcome(
        source.id, now=now(), ok=True, error=None, schedule_hours=schedule_hours
    )

    return CrawlResult(
        source_version_id=version.id,
        pages=tuple(outcomes),
        reused=sum(1 for o in outcomes if o.status == PageStatus.REUSED),
        fetched=sum(1 for o in outcomes if o.status == PageStatus.NEW),
        failures=failures,
    )


def _progress_payload(outcomes: Sequence[PageOutcome]) -> dict[str, Any]:
    """§15.8's `progress.page_failures`, exactly:
    `[{"canonical_url": …, "error_kind": …, "http_status": …}, …]`.

    Three keys, and the values are drawn from a `PageOutcome`, which
    cannot hold an exception or an address in the first place. The
    `error_kind` assertion below is not defensive noise: it is the one
    place a future per-page kind could leak into a builder-visible
    payload without passing through §15.8's closed vocabulary."""
    failures = [
        o
        for o in outcomes
        if o.status == PageStatus.FAILED and o.error_kind in _PAGE_FAILURE_KINDS
    ]
    for outcome in failures:
        assert outcome.error_kind in CRAWL_FAILURE_KINDS, (
            f"page failure kind {outcome.error_kind!r} is outside CRAWL_FAILURE_KINDS (§15.8)"
        )
    return {
        "page_failures": [
            {
                "canonical_url": outcome.canonical_url,
                "error_kind": outcome.error_kind,
                "http_status": outcome.http_status,
            }
            for outcome in failures
        ],
        "pages_total": len(outcomes),
        "pages_reused": sum(1 for o in outcomes if o.status == PageStatus.REUSED),
        "pages_fetched": sum(1 for o in outcomes if o.status == PageStatus.NEW),
    }
