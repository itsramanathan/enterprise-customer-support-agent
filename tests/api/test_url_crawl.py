"""TASK-0015.3 — `knowledge/url_crawl.py`'s crawl orchestration
(`docs/specs/phase2-contracts.md` §15.3/§15.8, ADR 0042).

Offline by construction: every test here injects a fake
`SafeHttpFetcher`, a frozen clock and a recording `sleep`, so nothing
reaches the network and nothing waits on wall-clock time. The repository
is a narrow in-memory double defined in this module rather than
`tests/api/_knowledge_fake_repository.py` — that file is TASK-0015.2's
and models the whole route surface; what `run_source_sync` depends on is
the much smaller crawl subset, and a double shaped to exactly that subset
is what makes "the crawl never touched the embedding provider" assertable
(the spy provider below raises on `embed`).

`tests/adapters/test_url_crawl_differential_reuse.py` imports the
builders here rather than re-declaring them — the two files test one
module and a second copy of the double would be free to drift from this
one.

Every test is a plain `def test_...()` with `asyncio.run(...)` inside —
there is no pytest-asyncio in this repository (`tests/api/conftest.py`'s
docstring).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

import pytest

from enterprise_support_agent.adapters.knowledge.chunking_fixed_window import (
    FixedWindowChunkingStrategy,
)
from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import (
    ClaimedJob,
    IngestionJobRow,
    KnowledgeSourceRow,
    PageRow,
    PageVersionRow,
    SourceSyncStateRow,
    SourceVersionRow,
    VersionSummary,
)
from enterprise_support_agent.domain.knowledge import ChunkingOptions
from enterprise_support_agent.knowledge.url_crawl import (
    CRAWL_FAILURE_KINDS,
    CrawlAllPagesFailedError,
    CrawlResult,
    CrawlDeadlineExceededError,
    CrawlSeedFetchFailedError,
    PageStatus,
    run_source_sync,
)
from enterprise_support_agent.ports.url_fetch import (
    CrawlPolicy,
    FetchRefused,
    FetchResponse,
)

# --- clock ------------------------------------------------------------

START = datetime(2026, 8, 30, 12, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    """An explicit clock (EXP-0013). `advance` is how a test reaches the
    wall-clock cap without sleeping — `run_source_sync` must read elapsed
    time through this callable and never through `datetime.now`."""

    def __init__(self, start: datetime = START) -> None:
        self.moment = start

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment = self.moment + timedelta(seconds=seconds)


class RecordingSleep:
    """Records the delays the crawl ASKS for and returns immediately. A
    test that actually waited 1+2+4 s would be a slow test proving
    nothing about the sequence (brief, "Notes on the four easiest to
    write vacuously")."""

    def __init__(self, clock: FakeClock | None = None) -> None:
        self.delays: list[float] = []
        self._clock = clock

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        if self._clock is not None:
            self._clock.advance(seconds)


# --- fetcher ----------------------------------------------------------

def html_page(body: str, *, comment: str = "") -> bytes:
    """An HTML document whose EXTRACTED text is `body`. `comment` lands in
    an HTML comment, which the parser sandbox strips — that is how the
    reuse tests vary the raw bytes while keeping the extracted text
    identical (probe run 2026-08-30: `parse_in_child` over `text/html`
    drops comments and `<script>`)."""
    return f"<html><body><p>{body}</p><!-- {comment} --></body></html>".encode("utf-8")


def ok_response(url: str, body: bytes, *, status: int = 200) -> FetchResponse:
    return FetchResponse(
        final_url=url,
        status=status,
        headers={"content-type": "text/html; charset=utf-8"},
        body=body,
        truncated=False,
    )


class FakeFetcher:
    """A `SafeHttpFetcher` double. `routes` maps a canonical URL to either
    a `FetchResponse`, an exception to raise, or a zero-argument callable
    returning one of those (for per-attempt sequences).

    Also records per-host concurrent entry/exit, which is what
    `test_per_host_concurrency_is_never_exceeded` asserts against — an
    assertion on a semaphore's `_value` would be testing the crawl's own
    construction rather than its behaviour.
    """

    def __init__(
        self,
        routes: Mapping[str, object],
        *,
        gate: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.routes = dict(routes)
        self.requested: list[str] = []
        self.live_per_host: dict[str, int] = {}
        self.max_live_per_host: dict[str, int] = {}
        self.max_live_total = 0
        self._live_total = 0
        self._gate = gate

    @staticmethod
    def _host(url: str) -> str:
        return url.split("://", 1)[1].split("/", 1)[0]

    async def fetch(self, url: str, *, policy: CrawlPolicy, max_body_bytes: int) -> FetchResponse:
        host = self._host(url)
        self.requested.append(url)
        self.live_per_host[host] = self.live_per_host.get(host, 0) + 1
        self._live_total += 1
        self.max_live_per_host[host] = max(self.max_live_per_host.get(host, 0), self.live_per_host[host])
        self.max_live_total = max(self.max_live_total, self._live_total)
        try:
            if self._gate is not None:
                await self._gate(url)
            else:
                # One event-loop turn, so overlapping fetches actually
                # overlap and the counters above mean something.
                await asyncio.sleep(0)
            outcome = self.routes.get(url)
            if outcome is None and url.endswith("/robots.txt"):
                # A site with no robots.txt. `RobotsCache` reads 404/410
                # as allow-all (§14.7's "Fetch outcomes"), which is what a
                # test that is not ABOUT robots wants. A test that IS
                # about robots routes `/robots.txt` explicitly. Without
                # this branch the unrouted robots fetch would come back a
                # transport refusal, `RobotsCache` would fail closed, and
                # every crawl test would silently be testing "robots
                # denied everything" instead of what it says it tests.
                return FetchResponse(
                    final_url=url, status=404, headers={}, body=b"", truncated=False
                )
            if outcome is None:
                raise FetchRefused("transport", "no route")
            if callable(outcome):
                outcome = outcome()
            if isinstance(outcome, BaseException):
                raise outcome
            assert isinstance(outcome, FetchResponse)
            return outcome
        finally:
            self.live_per_host[host] -= 1
            self._live_total -= 1


# --- embedding provider ------------------------------------------------

class SpyEmbeddingProvider:
    """Records what it was asked to embed. `forbidden=True` raises instead
    — the cleanest oracle for "reuse re-embedded nothing" (brief)."""

    dimensions = 64

    def __init__(self, *, forbidden: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.forbidden = forbidden

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if self.forbidden:
            raise AssertionError(
                "the embedding provider was called during a crawl that should have reused "
                f"every page by reference (§15.3); texts={texts!r}"
            )
        self.calls.append(list(texts))
        return [[0.5] * self.dimensions for _ in texts]


# --- repository double -------------------------------------------------

@dataclass
class StagedChunk:
    source_version_id: uuid.UUID
    page_version_id: uuid.UUID | None
    ordinal: int
    text: str
    embedding: list[float]


@dataclass
class CrawlRepositoryDouble:
    """Exactly the subset of `WorkspaceAgentRepository` a crawl calls.

    Deliberately NOT a subclass of TASK-0015.2's
    `FakeKnowledgeRepository`: this double asserts on WRITE SEQUENCES
    (which page version was staged against which snapshot, whether
    `record_job_progress` landed before activation), which that fake does
    not model, and inheriting it would make every crawl test depend on a
    file this subtask does not own.
    """

    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    source: KnowledgeSourceRow
    pages: dict[str, PageRow] = field(default_factory=dict)
    page_versions: dict[uuid.UUID, PageVersionRow] = field(default_factory=dict)
    # page_version_id of the version each canonical url has in the ACTIVE
    # snapshot, i.e. what `get_active_page_version` answers with.
    active_page_versions: dict[str, uuid.UUID] = field(default_factory=dict)
    members: list[tuple[uuid.UUID, uuid.UUID, int]] = field(default_factory=list)
    chunks: list[StagedChunk] = field(default_factory=list)
    versions: list[SourceVersionRow] = field(default_factory=list)
    copied_by_reference: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    sync_outcomes: list[dict[str, object]] = field(default_factory=list)
    progress_writes: list[dict[str, object]] = field(default_factory=list)
    activations: list[dict[str, object]] = field(default_factory=list)
    tombstone_calls: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    activation_succeeds: bool = True
    progress_write_succeeds: bool = True
    schedule_hours: int = 24

    # -- reads ---------------------------------------------------------

    async def get_source(self, workspace_id, agent_id, source_id) -> KnowledgeSourceRow | None:
        self.calls.append("get_source")
        if (workspace_id, agent_id, source_id) != (self.workspace_id, self.agent_id, self.source.id):
            return None
        return self.source

    async def get_source_sync_state(self, workspace_id, agent_id, source_id) -> SourceSyncStateRow | None:
        self.calls.append("get_source_sync_state")
        if (workspace_id, agent_id, source_id) != (self.workspace_id, self.agent_id, self.source.id):
            return None
        return SourceSyncStateRow(
            source_id=source_id,
            source_type=self.source.source_type,
            active_version_id=self.source.active_version_id,
            disabled_at=None,
            schedule_enabled=True,
            schedule_hours=self.schedule_hours,
            next_sync_at=None,
            last_sync_error=None,
            consecutive_sync_failures=0,
            page_count=len(self.members),
            tombstoned_count=0,
        )

    async def get_active_page_version(self, source_id, *, canonical_url: str) -> PageVersionRow | None:
        self.calls.append("get_active_page_version")
        page_version_id = self.active_page_versions.get(canonical_url)
        return None if page_version_id is None else self.page_versions[page_version_id]

    # -- writes --------------------------------------------------------

    async def append_source_version(
        self, workspace_id, agent_id, source_id, *, content, qa, actor_user_id, reason, request_id
    ) -> SourceVersionRow | None:
        self.calls.append("append_source_version")
        row = SourceVersionRow(
            id=uuid.uuid4(),
            source_id=source_id,
            version=len(self.versions) + 1,
            content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            content=content,
            qa=qa,
            status="staged",
            created_by=actor_user_id,
            created_at=START,
        )
        self.versions.append(row)
        return row

    async def upsert_page(self, workspace_id, agent_id, source_id, *, canonical_url: str, now) -> PageRow:
        self.calls.append("upsert_page")
        existing = self.pages.get(canonical_url)
        if existing is not None:
            return existing
        row = PageRow(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            agent_id=agent_id,
            source_id=source_id,
            canonical_url=canonical_url,
            first_seen_at=now,
            tombstoned_at=None,
        )
        self.pages[canonical_url] = row
        return row

    async def insert_page_version(
        self, page_id, *, fetched_at, http_status: int, content_sha256: str, content: str, byte_size: int
    ) -> PageVersionRow:
        self.calls.append("insert_page_version")
        row = PageVersionRow(
            id=uuid.uuid4(),
            page_id=page_id,
            fetched_at=fetched_at,
            http_status=http_status,
            content_sha256=content_sha256,
            content=content,
            byte_size=byte_size,
        )
        self.page_versions[row.id] = row
        return row

    async def add_snapshot_member(self, source_version_id, page_version_id, *, ordinal: int) -> None:
        self.calls.append("add_snapshot_member")
        key = (source_version_id, page_version_id)
        assert key not in {(sv, pv) for sv, pv, _ in self.members}, (
            "migration 0011's composite primary key forbids the same page version twice in one "
            f"snapshot; {key} was added again"
        )
        self.members.append((source_version_id, page_version_id, ordinal))

    async def copy_chunks_by_reference(self, source_version_id, page_version_id) -> int:
        self.calls.append("copy_chunks_by_reference")
        self.copied_by_reference.append((source_version_id, page_version_id))
        source_rows = [c for c in self.chunks if c.page_version_id == page_version_id]
        base = max((c.ordinal for c in self.chunks if c.source_version_id == source_version_id), default=-1) + 1
        for offset, existing in enumerate(source_rows):
            self.chunks.append(
                StagedChunk(
                    source_version_id=source_version_id,
                    page_version_id=page_version_id,
                    ordinal=base + offset,
                    text=existing.text,
                    embedding=list(existing.embedding),
                )
            )
        return len(source_rows)

    async def stage_page_chunks(
        self, source_version_id, page_version_id, chunks, *, workspace_id, agent_id, source_id
    ) -> int:
        self.calls.append("stage_page_chunks")
        base = max((c.ordinal for c in self.chunks if c.source_version_id == source_version_id), default=-1) + 1
        for offset, (text, embedding) in enumerate(chunks):
            self.chunks.append(
                StagedChunk(
                    source_version_id=source_version_id,
                    page_version_id=page_version_id,
                    ordinal=base + offset,
                    text=text,
                    embedding=list(embedding),
                )
            )
        return len(chunks)

    async def record_job_progress(self, job_id, *, progress, lease_owner: str) -> bool:
        self.calls.append("record_job_progress")
        self.progress_writes.append({"job_id": job_id, "progress": progress, "lease_owner": lease_owner})
        return self.progress_write_succeeds

    async def activate_version(
        self, workspace_id, source_id, version_id, *, expected_previous, actor_user_id, request_id, job_id, lease_owner
    ) -> bool:
        self.calls.append("activate_version")
        self.activations.append(
            {
                "version_id": version_id,
                "expected_previous": expected_previous,
                "job_id": job_id,
                "lease_owner": lease_owner,
            }
        )
        if not self.activation_succeeds:
            return False
        self.source = replace(self.source, active_version_id=version_id)
        for source_version_id, page_version_id, _ordinal in self.members:
            if source_version_id != version_id:
                continue
            page_version = self.page_versions[page_version_id]
            page = next(p for p in self.pages.values() if p.id == page_version.page_id)
            self.active_page_versions[page.canonical_url] = page_version_id
        return True

    async def tombstone_pages_absent_from(self, source_id, source_version_id, *, now) -> int:
        self.calls.append("tombstone_pages_absent_from")
        self.tombstone_calls.append((source_id, source_version_id))
        present = {pv for sv, pv, _ in self.members if sv == source_version_id}
        newly = 0
        for canonical_url, page in list(self.pages.items()):
            in_snapshot = any(self.page_versions[pv].page_id == page.id for pv in present)
            if in_snapshot:
                self.pages[canonical_url] = replace(page, tombstoned_at=None)
            elif page.tombstoned_at is None:
                self.pages[canonical_url] = replace(page, tombstoned_at=now)
                newly += 1
        return newly

    async def record_sync_outcome(self, source_id, *, now, ok: bool, error, schedule_hours: int) -> None:
        self.calls.append("record_sync_outcome")
        self.sync_outcomes.append(
            {"source_id": source_id, "now": now, "ok": ok, "error": error, "schedule_hours": schedule_hours}
        )


# --- builders ----------------------------------------------------------

def crawl_settings(**overrides: object) -> Settings:
    """A `Settings` carrying a crawl contact (without one, TASK-0014's
    `crawl_user_agent` refuses to build a fetcher at all) and small,
    explicit crawl bounds. `_env_file=None` keeps the repo-root `.env` out
    of these offline tests."""
    values: dict[str, object] = {
        "database_url": "postgresql://u:p@localhost:5432/db",
        "session_secret": "x" * 64,
        "knowledge_crawl_contact": "ops@example.com",
        "knowledge_crawl_concurrency": 4,
        "knowledge_crawl_per_host": 1,
        "knowledge_crawl_page_attempts": 3,
        "knowledge_crawl_wall_clock_s": 1800,
        "knowledge_crawl_max_pages": 200,
        # TASK-0012's recorded Darwin/arm64 finding: this host cannot
        # install an RLIMIT_AS/RLIMIT_DATA ceiling in a fresh spawned
        # child, so `parse_in_child` under the default `rlimit` policy
        # returns a ParseError here and every page would look
        # unparseable — the crawl would be green on a Linux CI box and
        # red on a developer's laptop for a reason having nothing to do
        # with crawling. `none` is refused outside development|test at
        # `Settings` construction (`api/config.py`), so this cannot leak
        # into production; the sandbox's wall-clock kill and RLIMIT_CPU
        # still apply either way.
        "knowledge_parse_memory_enforcement": "none",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type,call-arg]


def url_source(
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    seed_urls: list[str],
    active_version_id: uuid.UUID | None = None,
    max_pages: int = 50,
    max_depth: int = 0,
    sitemap_urls: list[str] | None = None,
    allowed_domains: list[str] | None = None,
) -> KnowledgeSourceRow:
    """A `url` source carrying §14.9's `crawl_config`.

    NOTE (reported to the orchestrator 2026-08-30, TASK-0015.3 GAP 1):
    `KnowledgeSourceRow.crawl_config` is the field TASK-0015.2 must add —
    migration 0011 creates the column and §15.1 item 2 says this task
    reads it, but the row dataclass, `_source_row` and the fake did not
    carry it. Until it lands this constructor raises `TypeError`, which is
    exactly the RED this test file is committed in."""
    hosts = allowed_domains or [u.split("://", 1)[1].split("/", 1)[0] for u in seed_urls]
    return KnowledgeSourceRow(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        agent_id=agent_id,
        source_type="url",
        title="Docs site",
        active_version_id=active_version_id,
        disabled_at=None,
        created_at=START,
        updated_at=START,
        active_version=(
            None
            if active_version_id is None
            else VersionSummary(
                id=active_version_id, version=1, content_sha256="prev", status="active", created_at=START
            )
        ),
        crawl_config={
            "seed_urls": seed_urls,
            "sitemap_urls": sitemap_urls or [],
            "allowed_domains": hosts,
            "path_rules": {"allow": [], "deny": []},
            "max_pages": max_pages,
            "max_depth": max_depth,
            "allowed_ports": [],
            "schedule_enabled": True,
            "schedule_hours": 24,
        },
    )


def sync_job(source: KnowledgeSourceRow, *, requested_by: uuid.UUID) -> ClaimedJob:
    return ClaimedJob(
        job=IngestionJobRow(
            id=uuid.uuid4(),
            source_id=source.id,
            source_version_id=None,
            status="running",
            error=None,
            started_at=START,
            finished_at=None,
            created_at=START,
            max_attempts=3,
            queue="ingestion",
            kind="source_sync",
            requested_by=requested_by,
            request_id="req-sync-1",
        ),
        workspace_id=source.workspace_id,
        agent_id=source.agent_id,
    )


async def crawl_optional(
    repository: CrawlRepositoryDouble,
    job: ClaimedJob,
    fetcher: FakeFetcher,
    *,
    settings: Settings | None = None,
    embedding_provider: SpyEmbeddingProvider | None = None,
    clock: FakeClock | None = None,
    sleep: RecordingSleep | None = None,
) -> CrawlResult | None:
    """`run_source_sync` with this file's doubles wired in, returning what
    it actually returns — including `None` when the lease was lost. Only
    the lost-lease test wants this; everything else wants `crawl` below,
    whose non-optional return keeps every caller free of `is not None`
    noise (and keeps the whole-tree mypy target clean, which an
    `Awaitable[object]` helper did not)."""
    resolved_clock = clock or FakeClock()
    return await run_source_sync(
        job,
        repository=repository,  # type: ignore[arg-type]
        settings=settings or crawl_settings(),
        fetcher=fetcher,
        embedding_provider=embedding_provider or SpyEmbeddingProvider(),
        chunker=FixedWindowChunkingStrategy(trace_id="t", session_id="s"),
        chunk_options=ChunkingOptions(strategy_name="fixed_window", window_size=800, overlap=100),
        lease_owner="worker:test:1",
        now=resolved_clock,
        sleep=sleep or RecordingSleep(),
    )


async def crawl(
    repository: CrawlRepositoryDouble,
    job: ClaimedJob,
    fetcher: FakeFetcher,
    *,
    settings: Settings | None = None,
    embedding_provider: SpyEmbeddingProvider | None = None,
    clock: FakeClock | None = None,
    sleep: RecordingSleep | None = None,
) -> CrawlResult:
    """`crawl_optional`, asserting the crawl actually produced a result.
    A `None` here means the lease was lost, which no test but the
    lost-lease one intends — surfacing it as an assertion beats every
    other test failing later with an unhelpful `NoneType` error."""
    result = await crawl_optional(
        repository,
        job,
        fetcher,
        settings=settings,
        embedding_provider=embedding_provider,
        clock=clock,
        sleep=sleep,
    )
    assert result is not None, "the crawl returned None — it lost its lease, which this test did not intend"
    return result


def one_source_fixture(
    routes: Mapping[str, object],
    *,
    seed_urls: list[str],
    **source_kwargs: object,
) -> tuple[CrawlRepositoryDouble, ClaimedJob, FakeFetcher]:
    workspace_id, agent_id, user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    source = url_source(workspace_id=workspace_id, agent_id=agent_id, seed_urls=seed_urls, **source_kwargs)  # type: ignore[arg-type]
    repository = CrawlRepositoryDouble(workspace_id=workspace_id, agent_id=agent_id, source=source)
    return repository, sync_job(source, requested_by=user_id), FakeFetcher(routes)


# --- tests -------------------------------------------------------------

def test_a_single_page_failure_does_not_fail_the_snapshot() -> None:
    """§15.8: "A per-page failure does not fail the snapshot." Two of
    three pages fetch cleanly; the third refuses. The crawl still
    activates, and the failure is reported in `progress.page_failures`
    rather than raised."""
    seed = "https://example.com/"
    good = "https://example.com/a"
    bad = "https://example.com/b"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {
                seed: ok_response(seed, html_page("index page")),
                good: ok_response(good, html_page("good page")),
                bad: FetchRefused("transport", "unreachable"),
            },
            seed_urls=[seed, good, bad],
        )
        result = await crawl(repository, job, fetcher)

        assert len(result.failures) == 1
        assert result.failures[0].canonical_url == bad
        assert result.failures[0].status == PageStatus.FAILED
        assert result.failures[0].error_kind in CRAWL_FAILURE_KINDS
        assert result.fetched == 2
        assert len(repository.activations) == 1
        assert repository.sync_outcomes[-1]["ok"] is True

        progress = repository.progress_writes[-1]["progress"]
        assert isinstance(progress, dict)
        assert [entry["canonical_url"] for entry in progress["page_failures"]] == [bad]

    asyncio.run(_run())


def test_a_failed_page_keeps_its_previous_version_in_the_new_snapshot() -> None:
    """§15.8: "A page whose fetch fails keeps its previous page version in
    the new snapshot, if it has one, by the same membership-row mechanism
    §15.3 uses for reuse." The failing page has an active page version, so
    the new snapshot must carry a membership row pointing at it — the page
    keeps serving its last good content."""
    seed = "https://example.com/"
    flaky = "https://example.com/flaky"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {
                seed: ok_response(seed, html_page("index")),
                flaky: FetchRefused("transport", "unreachable"),
            },
            seed_urls=[seed, flaky],
            active_version_id=uuid.uuid4(),
        )
        previous_page = await repository.upsert_page(
            repository.workspace_id, repository.agent_id, repository.source.id, canonical_url=flaky, now=START
        )
        previous_version = await repository.insert_page_version(
            previous_page.id,
            fetched_at=START,
            http_status=200,
            content_sha256="old-sha",
            content="last good content",
            byte_size=17,
        )
        repository.active_page_versions[flaky] = previous_version.id

        result = await crawl(repository, job, fetcher)

        snapshot_members = {pv for sv, pv, _ in repository.members if sv == result.source_version_id}
        assert previous_version.id in snapshot_members, (
            "a failed page with an active version must be carried forward into the new snapshot"
        )
        assert any(outcome.canonical_url == flaky and outcome.status == PageStatus.FAILED for outcome in result.pages)

    asyncio.run(_run())


def test_seed_fetch_failure_fails_the_snapshot() -> None:
    """§15.8 failure condition 1: "the seed fetch fails (there is nothing
    to crawl)". Every seed refuses, so the whole snapshot fails — and
    `record_sync_outcome` is still written, with `ok=False` and a
    TRANSLATED code (never `str(exc)`)."""
    seed = "https://example.com/"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {seed: FetchRefused("address_forbidden", "refused", reason="loopback")},
            seed_urls=[seed],
        )
        with pytest.raises(CrawlSeedFetchFailedError):
            await crawl(repository, job, fetcher)

        assert repository.activations == []
        outcome = repository.sync_outcomes[-1]
        assert outcome["ok"] is False
        error = outcome["error"]
        assert isinstance(error, str) and "Support code:" in error
        assert "FetchRefused" not in error and "refused" not in error

    asyncio.run(_run())


def test_all_pages_failing_fails_the_snapshot() -> None:
    """§15.8 failure condition 2, and the reviewer's adversarial case 5:
    the predicate is "every ATTEMPTED page failed", not "`max_pages`
    failures occurred". This site has three pages and `max_pages` is 200;
    3/3 failing must fail the snapshot.

    The frontier here reaches PAST its seeds — a sitemap the crawl reads
    successfully contributes two more pages — which is what separates
    this from `seed_fetch_failed`. §15.8 glosses condition 1 as "the seed
    fetch fails (THERE IS NOTHING TO CRAWL)"; here there was plenty to
    crawl and every bit of it failed. Without a non-seed frontier the two
    conditions are indistinguishable and one of them is dead code."""
    seed = "https://example.com/"
    sitemap = "https://example.com/sitemap.xml"
    a = "https://example.com/a"
    b = "https://example.com/b"
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{a}</loc></url><url><loc>{b}</loc></url>"
        "</urlset>"
    ).encode("utf-8")

    async def _run() -> None:
        repository, job, _ = one_source_fixture(
            {}, seed_urls=[seed], sitemap_urls=[sitemap], max_pages=200
        )
        fetcher = FakeFetcher(
            {
                sitemap: FetchResponse(
                    final_url=sitemap,
                    status=200,
                    headers={"content-type": "application/xml"},
                    body=sitemap_xml,
                    truncated=False,
                ),
                seed: FetchRefused("transport", "unreachable"),
                a: FetchRefused("transport", "unreachable"),
                b: FetchRefused("timeout", "slow"),
            }
        )
        with pytest.raises(CrawlAllPagesFailedError):
            await crawl(repository, job, fetcher, settings=crawl_settings(knowledge_crawl_max_pages=200))

        assert {a, b} <= set(fetcher.requested), "the sitemap pages must actually have been attempted"
        assert repository.activations == []
        assert repository.sync_outcomes[-1]["ok"] is False

    asyncio.run(_run())


def test_wall_clock_cap_ends_the_crawl_and_fails_the_job() -> None:
    """§15.8 failure condition 3: "the job exceeds its wall-clock cap,
    `KNOWLEDGE_CRAWL_WALL_CLOCK_S`". The clock is advanced by the fetcher
    itself, so the deadline is reached deterministically without any test
    waiting on real time."""
    seed = "https://example.com/"
    a = "https://example.com/a"

    async def _run() -> None:
        clock = FakeClock()
        repository, job, fetcher = one_source_fixture({}, seed_urls=[seed, a])

        async def _slow(url: str) -> None:
            clock.advance(20)

        fetcher = FakeFetcher(
            {seed: ok_response(seed, html_page("index")), a: ok_response(a, html_page("a"))},
            gate=_slow,
        )
        with pytest.raises(CrawlDeadlineExceededError):
            await crawl(
                repository,
                job,
                fetcher,
                settings=crawl_settings(knowledge_crawl_wall_clock_s=10, knowledge_crawl_concurrency=1),
                clock=clock,
            )

        assert repository.activations == []
        assert repository.sync_outcomes[-1]["ok"] is False

    asyncio.run(_run())


def test_a_page_is_retried_three_times_with_growing_backoff() -> None:
    """§15.8: "Each page gets up to `KNOWLEDGE_CRAWL_PAGE_ATTEMPTS`
    attempts with exponential backoff between attempts."

    The assertion is on the REQUESTED delays and on the attempt count, not
    on elapsed time — `RecordingSleep` returns immediately. A `transport`
    refusal is retried (it is the transport outcome, not a policy
    decision); the delays must strictly grow.
    """
    seed = "https://example.com/"

    async def _run() -> None:
        attempts: list[int] = []

        def _always_transport() -> BaseException:
            attempts.append(1)
            return FetchRefused("transport", "unreachable")

        repository, job, _ = one_source_fixture({}, seed_urls=[seed])
        fetcher = FakeFetcher({seed: _always_transport})
        sleep = RecordingSleep()

        with pytest.raises(CrawlSeedFetchFailedError):
            await crawl(
                repository,
                job,
                fetcher,
                settings=crawl_settings(knowledge_crawl_page_attempts=3),
                sleep=sleep,
            )

        assert len(attempts) == 3, f"expected 3 attempts, saw {len(attempts)}"
        assert len(sleep.delays) == 2, f"expected 2 backoffs between 3 attempts, saw {sleep.delays}"
        assert sleep.delays[1] > sleep.delays[0], f"backoff must grow, got {sleep.delays}"

    asyncio.run(_run())


def test_a_policy_refusal_is_never_retried() -> None:
    """§15.8: "A `FetchRefused` is a policy decision, not a transient
    error, and is never retried; only transport and timeout kinds are."
    Retrying an SSRF probe three times turns one probe into three and
    hides the refusal inside a timeout (reviewer adversarial case 2)."""
    seed = "https://example.com/"

    async def _run() -> None:
        attempts: list[int] = []

        def _address_refused() -> BaseException:
            attempts.append(1)
            return FetchRefused("address_forbidden", "refused", reason="loopback")

        repository, job, _ = one_source_fixture({}, seed_urls=[seed])
        sleep = RecordingSleep()
        with pytest.raises(CrawlSeedFetchFailedError):
            await crawl(repository, job, FakeFetcher({seed: _address_refused}), sleep=sleep)

        assert attempts == [1], f"a policy refusal must be attempted exactly once, saw {len(attempts)}"
        assert sleep.delays == [], "a policy refusal must not sleep between attempts"

    asyncio.run(_run())


def test_per_host_concurrency_is_never_exceeded() -> None:
    """`KNOWLEDGE_CRAWL_PER_HOST` (default 1) bounds in-flight fetches per
    host; `KNOWLEDGE_CRAWL_CONCURRENCY` bounds them globally. Asserted
    from the fetcher's own observed concurrent entries — an assertion on a
    semaphore's `_value` would be testing the crawl's construction rather
    than its behaviour (brief)."""
    host_a = [f"https://a.example.com/{n}" for n in range(6)]
    host_b = [f"https://b.example.com/{n}" for n in range(6)]

    async def _run() -> None:
        workspace_id, agent_id, user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        source = url_source(
            workspace_id=workspace_id,
            agent_id=agent_id,
            seed_urls=host_a + host_b,
            allowed_domains=["a.example.com", "b.example.com"],
        )
        repository = CrawlRepositoryDouble(workspace_id=workspace_id, agent_id=agent_id, source=source)
        job = sync_job(source, requested_by=user_id)

        async def _yield_a_few(url: str) -> None:
            for _ in range(4):
                await asyncio.sleep(0)

        fetcher = FakeFetcher(
            {url: ok_response(url, html_page(f"page {url}")) for url in host_a + host_b},
            gate=_yield_a_few,
        )
        await crawl(
            repository,
            job,
            fetcher,
            settings=crawl_settings(knowledge_crawl_concurrency=4, knowledge_crawl_per_host=2),
        )

        assert fetcher.max_live_per_host["a.example.com"] <= 2, fetcher.max_live_per_host
        assert fetcher.max_live_per_host["b.example.com"] <= 2, fetcher.max_live_per_host
        assert fetcher.max_live_total <= 4, fetcher.max_live_total
        assert fetcher.max_live_total > 1, "the crawl ran fully serially — the concurrency bound is untested"

    asyncio.run(_run())


def test_page_failures_progress_never_contains_a_raw_exception_or_an_ip() -> None:
    """§15.8: `progress.page_failures`' `error_kind` "is never a raw
    exception string and never a resolved IP address — a failure record
    that leaked the address a hostname resolved to would hand back exactly
    the network information §14.2 exists to withhold."

    The underlying failure deliberately carries both a private address and
    a credential in its message; neither may appear anywhere in the
    serialised progress."""
    seed = "https://example.com/"
    leaky = "https://example.com/leaky"

    async def _run() -> None:
        repository, job, _ = one_source_fixture({}, seed_urls=[seed, leaky])
        fetcher = FakeFetcher(
            {
                seed: ok_response(seed, html_page("index")),
                leaky: FetchRefused(
                    "address_forbidden",
                    "refused: example.com resolved to 10.0.0.5 while presenting secret-token",
                    reason="private_v4",
                ),
            }
        )
        await crawl(repository, job, fetcher)

        serialised = json.dumps(repository.progress_writes[-1]["progress"], default=str)
        assert "10.0.0.5" not in serialised, serialised
        assert "secret-token" not in serialised, serialised
        assert "FetchRefused" not in serialised, serialised
        failures = repository.progress_writes[-1]["progress"]["page_failures"]  # type: ignore[index]
        # PER-PAGE kinds only. `seed_fetch_failed`, `all_pages_failed` and
        # `crawl_deadline_exceeded` describe the snapshot, not a page, and
        # are reported on the job row's own `error` — listing them here
        # would tell a builder that N pages failed when the run actually
        # ran out of time once.
        assert failures and all(
            entry["error_kind"] in {"page_fetch_failed", "page_parse_failed", "page_too_large"}
            for entry in failures
        )
        assert all(set(entry) == {"canonical_url", "error_kind", "http_status"} for entry in failures)

    asyncio.run(_run())


def test_activation_uses_the_existing_compare_and_swap() -> None:
    """§15.3: "Activation flips the source's `active_version_id` to the new
    snapshot through the EXISTING compare-and-swap; no second activation
    path is introduced." `expected_previous` must be the version that was
    active when the run STARTED, and the tombstone sweep runs only after a
    successful CAS."""
    seed = "https://example.com/"
    previously_active = uuid.uuid4()

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {seed: ok_response(seed, html_page("index"))},
            seed_urls=[seed],
            active_version_id=previously_active,
        )
        result = await crawl(repository, job, fetcher)

        assert len(repository.activations) == 1
        activation = repository.activations[0]
        assert activation["expected_previous"] == previously_active
        assert activation["version_id"] == result.source_version_id
        assert activation["job_id"] == job.job.id
        assert activation["lease_owner"] == "worker:test:1"
        assert repository.tombstone_calls == [(repository.source.id, result.source_version_id)]
        assert repository.calls.index("activate_version") < repository.calls.index("tombstone_pages_absent_from")

    asyncio.run(_run())


def test_a_lost_activation_race_does_not_tombstone_or_report_success() -> None:
    """The CAS is a race a recovering claimant can win. When it does, the
    half-built snapshot must not be swept into the tombstone table and the
    sync must not be recorded as a success — §15.4's "membership is the
    sole authority" only holds if a snapshot that never activated changes
    nothing."""
    seed = "https://example.com/"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {seed: ok_response(seed, html_page("index"))}, seed_urls=[seed]
        )
        repository.activation_succeeds = False
        with pytest.raises(Exception) as caught:
            await crawl(repository, job, fetcher)
        assert not isinstance(caught.value, AssertionError)

        assert repository.tombstone_calls == []
        assert repository.sync_outcomes[-1]["ok"] is False

    asyncio.run(_run())


def test_the_sha_is_computed_over_sanitized_text_not_raw_bytes() -> None:
    """§15.3: `content_sha256` is "computed over the sanitized extracted
    text, not the raw bytes". Hashing raw bytes would make reuse never
    fire on any page carrying a timestamp or a CSRF token, and would let
    the hash itself carry an unsanitized value (§1's reason for the rule).

    Asserted directly on the persisted page version: the extracted text
    contains an email address, and the stored hash must be the hash of the
    SCRUBBED text."""
    seed = "https://example.com/"
    body = b"<html><body><p>Write to alice@example.com today</p></body></html>"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture({seed: ok_response(seed, body)}, seed_urls=[seed])
        await crawl(repository, job, fetcher)

        assert len(repository.page_versions) == 1
        stored = next(iter(repository.page_versions.values()))
        assert "alice@example.com" not in stored.content
        assert stored.content == sanitize(stored.content)
        assert stored.content_sha256 == hashlib.sha256(stored.content.encode("utf-8")).hexdigest()
        assert stored.content_sha256 != hashlib.sha256(body).hexdigest()

    asyncio.run(_run())


def test_a_lost_lease_at_the_progress_write_stops_the_sync_writing_anything_further() -> None:
    """`record_job_progress` returns `False` when the lease is gone — its
    own docstring: "the caller has lost the lease and should stop".

    This matters more than it looks. `record_sync_outcome` is scoped to
    the SOURCE, not to the job, and carries no lease guard of its own, so
    a worker that kept going after losing its lease would overwrite the
    recovering claimant's freshly written `next_sync_at` /
    `last_sync_error` / failure counter with its own stale view — the
    INV-KNOW-0003 class ("a worker that lost its lease can never
    overwrite a successor's work"), reached through the one write that
    cannot defend itself.

    So: nothing further is written. No activation, no tombstone sweep, no
    sync outcome."""
    seed = "https://example.com/"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {seed: ok_response(seed, html_page("index"))}, seed_urls=[seed]
        )
        repository.progress_write_succeeds = False

        result = await crawl_optional(repository, job, fetcher)

        assert result is None, "a crawl that lost its lease returns nothing to act on"
        assert repository.activations == [], "a lost lease must not activate a snapshot"
        assert repository.tombstone_calls == [], "a lost lease must not sweep tombstones"
        assert repository.sync_outcomes == [], (
            "record_sync_outcome is source-scoped and unguarded — a worker that lost its lease "
            "writing it would clobber the recovering claimant's schedule"
        )

    asyncio.run(_run())


def test_two_frontier_urls_that_redirect_to_one_page_produce_one_membership_row() -> None:
    """Sitemaps routinely list both `/a` and `/a/`, or a `www.` and a bare
    host, that redirect to a single canonical page. The frontier is
    deduped by REQUEST url; the snapshot is keyed by the FINAL url the
    fetcher returns, and those are different things.

    Two frontier entries collapsing to one page must produce ONE
    membership row. Without a guard the reuse path calls
    `add_snapshot_member` twice for the same page version and migration
    0011's composite primary key raises — which escapes the gather and
    fails the whole sync as an internal error, on input a real sitemap
    produces."""
    slash = "https://example.com/a/"
    bare = "https://example.com/a"
    final = "https://example.com/a"

    async def _run() -> None:
        repository, job, _ = one_source_fixture({}, seed_urls=[slash, bare], active_version_id=uuid.uuid4())
        body = html_page("one canonical page")
        # BOTH requests land on the same final url — that is what a
        # redirect looks like through `SafeHttpFetcher`, which returns the
        # canonical url of the hop that actually answered (§14.6).
        fetcher = FakeFetcher({slash: ok_response(final, body), bare: ok_response(final, body)})

        result = await crawl(repository, job, fetcher)

        members = [(sv, pv) for sv, pv, _ in repository.members if sv == result.source_version_id]
        assert len(members) == 1, f"one page must produce one membership row, got {members}"
        assert len(repository.page_versions) == 1, "one page must produce one page version"
        # Two frontier entries were attempted, so there are two outcomes —
        # but only ONE of them did any work. The second reports the page
        # it collapsed onto, under the FINAL url, so a reader of
        # `progress` sees where the duplicate went rather than a
        # phantom second page.
        assert len(result.pages) == 2
        assert [o.canonical_url for o in result.pages] == [final, final]
        assert len([o for o in result.pages if o.status == PageStatus.NEW]) == 1
        assert result.fetched == 1

    asyncio.run(_run())


def test_a_carried_forward_page_still_contributes_chunks_to_the_new_snapshot() -> None:
    """§15.8: a failed page "KEEPS ITS PREVIOUS PAGE VERSION in the new
    snapshot" — and the point of keeping it is that the page keeps
    ANSWERING. A membership row alone does not do that.

    `retrieve()` admits a chunk on `c.source_version_id =
    s.active_version_id` (repository.py). Chunk rows belong to a
    snapshot, not to a page version, so a carried-forward page whose
    chunks were never copied into the new snapshot contributes nothing
    to any answer — its text silently disappears the moment the new
    snapshot activates, and comes back only when the page next fetches
    cleanly. That is the opposite of "keeps serving its last good
    content", and nothing else in this suite would notice.

    Adopted from the independent reviewer's RED (2026-08-30)."""
    seed = "https://example.com/"
    flaky = "https://example.com/flaky"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {
                seed: ok_response(seed, html_page("index")),
                flaky: FetchRefused("transport", "unreachable"),
            },
            seed_urls=[seed, flaky],
            active_version_id=uuid.uuid4(),
        )
        previous_page = await repository.upsert_page(
            repository.workspace_id, repository.agent_id, repository.source.id,
            canonical_url=flaky, now=START,
        )
        previous_version = await repository.insert_page_version(
            previous_page.id, fetched_at=START, http_status=200,
            content_sha256="old-sha", content="last good content", byte_size=17,
        )
        repository.active_page_versions[flaky] = previous_version.id
        # The page's chunks as they exist under the CURRENTLY ACTIVE
        # snapshot — what a copy-by-reference would carry forward.
        active_version_id = repository.source.active_version_id
        assert active_version_id is not None, "this fixture seeds an active snapshot"
        repository.chunks.append(
            StagedChunk(
                source_version_id=active_version_id,
                page_version_id=previous_version.id,
                ordinal=0,
                text="last good content",
                embedding=[0.1, 0.2],
            )
        )

        result = await crawl(repository, job, fetcher)

        carried = [
            c
            for c in repository.chunks
            if c.source_version_id == result.source_version_id
            and c.page_version_id == previous_version.id
        ]
        assert carried, (
            "a carried-forward page contributed NO chunk row to the new snapshot, so "
            "retrieval (chunks.source_version_id = active_version_id) drops its content "
            "entirely — the membership row alone keeps nothing"
        )

    asyncio.run(_run())


def test_a_redirect_onto_a_failed_page_does_not_put_two_versions_of_it_in_one_snapshot() -> None:
    """One snapshot may hold at most one version of any given page.

    Migration 0011's composite primary key forbids the same PAGE VERSION
    twice, which is a weaker claim than it looks: two DIFFERENT versions
    of one page satisfy it. That is reachable whenever a frontier entry
    fails and carries its previous version forward while another entry
    redirects onto the same page and fetches cleanly — a stale version
    and a fresh one, both members, both feeding retrieval.

    The fresh fetch must win: carrying a stale version forward is a
    fallback for a page nothing could reach, not a competitor to a page
    that answered.

    Adopted from the independent reviewer's RED (2026-08-30)."""
    seed = "https://example.com/"
    target = "https://example.com/doc"
    alias = "https://example.com/doc-alias"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {
                seed: ok_response(seed, html_page("index")),
                # `target` fetched directly fails; `alias` redirects onto
                # it and answers normally.
                target: FetchRefused("transport", "unreachable"),
                alias: ok_response(target, html_page("fresh documentation body")),
            },
            seed_urls=[seed, target, alias],
            active_version_id=uuid.uuid4(),
        )
        previous_page = await repository.upsert_page(
            repository.workspace_id, repository.agent_id, repository.source.id,
            canonical_url=target, now=START,
        )
        previous_version = await repository.insert_page_version(
            previous_page.id, fetched_at=START, http_status=200,
            content_sha256="old-sha", content="stale documentation body", byte_size=24,
        )
        repository.active_page_versions[target] = previous_version.id

        result = await crawl(repository, job, fetcher)

        members = [pv for sv, pv, _ in repository.members if sv == result.source_version_id]
        pages_of_members = [repository.page_versions[pv].page_id for pv in members]
        assert len(pages_of_members) == len(set(pages_of_members)), (
            "one snapshot holds two page versions of the same page: the stale carried-forward "
            f"version and the fresh one. members={members}"
        )
        # And the FRESH one is the one that survived.
        assert previous_version.id not in members, (
            "the stale carried-forward version won over a page that fetched cleanly"
        )

    asyncio.run(_run())
