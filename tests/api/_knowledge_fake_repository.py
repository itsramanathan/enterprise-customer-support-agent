"""In-memory `WorkspaceAgentRepository` double for the knowledge routes
(TASK-0004 c2), shared by `test_knowledge_sources.py` and
`test_retrieval_preview.py` — factored out rather than duplicated per
this codebase's own extraction discipline (`routes/v1.py`'s
`require_limit_when_offset_given`, this task's other half).

Mirrors the CONTRACT `api/repository.py`'s Protocol methods document
(disabled/not-found shapes, the CAS semantics of `activate_version`,
"one audit event per mutation") closely enough for shape/validation/
authz tests — it is not a database, and infra-kind claims (real
`FOR UPDATE` locking, real concurrent-write races, real pgvector
distance) stay on `tests/api/test_ingestion_activation.py`'s
`@pytest.mark.infra` suite against real Postgres, per the team-lead
brief's own split.
"""
from __future__ import annotations

import math
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from enterprise_support_agent.api.repository import (
    AgentConfigVersionRow,
    AgentRow,
    AgentSyncEnqueueResult,
    BlobNotAvailableError,
    ClaimedJob,
    FileSourceSummary,
    IngestionJobConflictError,
    IngestionJobRow,
    JobSummary,
    KnowledgeSourceRow,
    MembershipRow,
    PageRow,
    PageVersionRow,
    RetrievedChunkRow,
    SourceAlreadyDisabledError,
    SourceDisabledError,
    SourceNotFoundError,
    SourceSyncStateRow,
    SourceVersionRow,
    StorageQuotaExceededError,
    VersionSummary,
)
from enterprise_support_agent.domain.knowledge import (
    AgentStorageSummary,
    BlobRow,
    PruneResult,
    WorkspaceStorageSummary,
    blob_accounted_bytes,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _Chunk:
    id: uuid.UUID
    source_id: uuid.UUID
    source_version_id: uuid.UUID
    ordinal: int
    text: str
    embedding: list[float]
    # TASK-0015 (§15.1): NULL for text/qa/file chunks, exactly as the
    # column is. Defaulted so every pre-existing construction site in this
    # fake keeps working unchanged.
    page_version_id: uuid.UUID | None = None


@dataclass
class _SourceState:
    id: uuid.UUID
    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    source_type: str
    title: str
    active_version_id: uuid.UUID | None = None
    disabled_at: datetime | None = None
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    versions: list[SourceVersionRow] = field(default_factory=list)
    jobs: list[IngestionJobRow] = field(default_factory=list)
    # TASK-0015 (§15.1/§15.9): the sync-state columns migration 0011 adds
    # to knowledge_sources, plus 0008's two. Same defaults as the real
    # columns — `consecutive_sync_failures` starts at 0 rather than None
    # so the backoff arithmetic needs no null guard here either.
    schedule_enabled: bool = False
    schedule_hours: int = 24
    # TASK-0015 (§15.1): paired with source_type='url' in the schema.
    crawl_config: dict[str, object] | None = None
    next_sync_at: datetime | None = None
    last_sync_error: str | None = None
    consecutive_sync_failures: int = 0


class FakeKnowledgeRepository:
    def __init__(self, *, agents: list[AgentRow], memberships: list[MembershipRow]) -> None:
        self._agents = {a.id: a for a in agents}
        self._memberships = {(m.workspace_id, m.user_id): m for m in memberships}
        self._sources: dict[uuid.UUID, _SourceState] = {}
        self._chunks: list[_Chunk] = []
        self.audit_events: list[dict[str, object]] = []
        # TASK-0011: file storage foundation (§12).
        self._blobs: dict[uuid.UUID, BlobRow] = {}
        self._workspace_storage: dict[uuid.UUID, dict[str, int]] = {}
        self._reconcile_jobs: dict[uuid.UUID, IngestionJobRow] = {}
        # TASK-0015: the URL snapshot model (§15.1). Three stores for the
        # three lifetimes — identity, content, membership — kept apart
        # here exactly as migration 0011 keeps them apart in the schema, so
        # a test that relies on a page version outliving the snapshot that
        # created it (§15.2) behaves the same offline as it does live.
        self._pages: dict[uuid.UUID, PageRow] = {}
        self._page_versions: dict[uuid.UUID, PageVersionRow] = {}
        self._members: set[tuple[uuid.UUID, uuid.UUID]] = set()
        # TASK-0010 group (c): call log the worker-mode route tests assert
        # against — a worker-mode `POST .../train` must construct/run no
        # stage code, so `claim_job`/`stage_chunks`/`activate_version`
        # (the pipeline's actual work) must never appear here.
        self.calls: list[str] = []

    # --- test seeding (TASK-0013.1; `_`-prefixed per INV-API-0002: not repository surface) ---------------------------------------

    def _seed_source(
        self,
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        contents: list[str],
        source_type: str = "text",
        title: str = "Doc",
        active_index: int | None = None,
        scan_status: str | None = None,
        file_name: str | None = None,
        crawl_config: dict[str, object] | None = None,
    ) -> uuid.UUID:
        """Seed a source carrying `contents` as versions 1..N, optionally
        with the serving pointer parked on `contents[active_index]`.

        EXP-0008: this expresses the *specification*, not the asyncpg
        implementation's control flow. "Active" here is exactly what
        `knowledge_sources.active_version_id` points at — set as a
        pointer, never inferred from a version row's `status` string, and
        with no fallback to the newest row when `active_index is None`.
        Tests that need the real activation path still go through
        `activate_version`; this is for reads that only care about the
        pointer's resting position.
        """
        source_id = uuid.uuid4()
        versions = [
            SourceVersionRow(
                id=uuid.uuid4(),
                source_id=source_id,
                version=number,
                content_sha256=f"sha-{hash(content)}",
                content=content,
                qa=None,
                # `staged` for every row: the pointer below is what makes
                # one of them active, so a status string can never stand
                # in for it.
                status="staged",
                created_by=uuid.uuid4(),
                created_at=_now(),
                file_name=file_name,
                scan_status=scan_status,
            )
            for number, content in enumerate(contents, start=1)
        ]
        state = _SourceState(
            id=source_id,
            workspace_id=workspace_id,
            agent_id=agent_id,
            source_type=source_type,
            title=title,
            versions=versions,
            active_version_id=None if active_index is None else versions[active_index].id,
            # Mirrors 0011's pairing CHECK: a url source always has a
            # config, anything else never does. A caller that seeds a url
            # source without one gets the default the real schema would
            # have refused, so offline tests cannot drift into a shape the
            # database would reject.
            crawl_config=(crawl_config if crawl_config is not None
                          else ({"seed_urls": ["https://example.invalid/"]} if source_type == "url" else None)),
        )
        self._sources[source_id] = state
        return source_id

    # --- tenancy plumbing every knowledge route depends on -----------------

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        return self._memberships.get((workspace_id, user_id))

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        agent = self._agents.get(agent_id)
        if agent is None or agent.workspace_id != workspace_id:
            return None
        return agent

    async def list_agents(
        self, workspace_id: uuid.UUID, *, limit: int | None = None, offset: int | None = None
    ) -> list[AgentRow]:
        # TASK-0011: `GET /api/v1/workspaces/{ws}/storage` (routes/v1.py)
        # calls this to build `readable_agent_ids` — no pagination is
        # ever requested by that route, so `limit`/`offset` support here
        # is minimal (unpaginated slice, matching `list_sources`'s own
        # no-params byte-identical path) rather than a full reimplementation
        # of `list_agents`'s Protocol-level paging contract.
        agents = sorted(
            (a for a in self._agents.values() if a.workspace_id == workspace_id), key=lambda a: (a.created_at, a.id)
        )
        if limit is None and offset is None:
            return agents
        return agents[(offset or 0) : (offset or 0) + (limit or len(agents))]

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        return sum(1 for a in self._agents.values() if a.workspace_id == workspace_id)

    # --- helpers -------------------------------------------------------

    def _get(self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID) -> _SourceState | None:
        state = self._sources.get(source_id)
        if state is None or state.workspace_id != workspace_id or state.agent_id != agent_id:
            return None
        return state

    def _audit(
        self,
        *,
        action: str,
        resource_type: str,
        resource_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        details: dict[str, object] | None = None,
    ) -> None:
        # TASK-0011: `details` backs
        # test_upload_refused_audit_carries_only_reason_kind_byte_size_and_mime_declared
        # — `release_blob` is the only caller that passes it today
        # (`{reason_kind, byte_size, mime_declared}`, §12.3's own closing
        # sentence: "never the filename or any content").
        event: dict[str, object] = {
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "actor_user_id": actor_user_id,
        }
        if details is not None:
            event["details"] = details
        self.audit_events.append(event)

    def _row(self, state: _SourceState) -> KnowledgeSourceRow:
        active = next((v for v in state.versions if v.id == state.active_version_id), None)
        latest = state.versions[-1] if state.versions else None
        latest_job = state.jobs[-1] if state.jobs else None
        return KnowledgeSourceRow(
            id=state.id,
            workspace_id=state.workspace_id,
            agent_id=state.agent_id,
            source_type=state.source_type,
            title=state.title,
            active_version_id=state.active_version_id,
            disabled_at=state.disabled_at,
            created_at=state.created_at,
            updated_at=state.updated_at,
            active_version=(
                VersionSummary(
                    id=active.id, version=active.version, content_sha256=active.content_sha256,
                    status=active.status, created_at=active.created_at,
                )
                if active is not None
                else None
            ),
            latest_version=(
                VersionSummary(
                    id=latest.id, version=latest.version, content_sha256=latest.content_sha256,
                    status=latest.status, created_at=latest.created_at,
                )
                if latest is not None
                else None
            ),
            latest_job=(
                JobSummary(id=latest_job.id, status=latest_job.status, error=latest_job.error, finished_at=latest_job.finished_at)
                if latest_job is not None
                else None
            ),
            file=self._file_summary(state, latest),
            crawl_config=state.crawl_config,  # type: ignore[arg-type]
        )

    def _file_summary(self, state: "_SourceState", latest: SourceVersionRow | None) -> FileSourceSummary | None:
        """Mirrors `api/repository.py::_file_summary` for the fake:
        `null` unless the source is `file`-typed and its LATEST version
        actually carries file columns."""
        if state.source_type != "file" or latest is None or latest.file_name is None:
            return None
        blob = self._blobs.get(latest.blob_id) if latest.blob_id is not None else None
        return FileSourceSummary(
            name=latest.file_name,
            mime_type=latest.mime_type or "",
            byte_size=latest.byte_size or 0,
            scan_status=latest.scan_status or "pending",
            blob_state=blob.state if blob is not None else "",
            scan_engine=latest.scan_engine,
            scan_signature_version=latest.scan_signature_version,
            scanned_at=latest.scanned_at,
        )

    # --- source CRUD (c2 surface 1) -------------------------------------

    async def create_source(
        self, workspace_id, agent_id, *, source_type, title, content, qa, actor_user_id, reason,
        request_id, crawl_config=None
    ) -> KnowledgeSourceRow:
        source_id = uuid.uuid4()
        content_sha256 = f"sha-{hash(content)}"
        version = SourceVersionRow(
            id=uuid.uuid4(), source_id=source_id, version=1, content_sha256=content_sha256,
            content=content, qa=qa, status="staged", created_by=actor_user_id, created_at=_now(),
        )
        # Mirrors migration 0011's pairing CHECK rather than trusting the
        # caller: a url source without a config, or a non-url source with
        # one, is refused HERE too, so an offline test cannot pass against
        # a shape the real database would reject (§16.1).
        if (source_type == "url") != (crawl_config is not None):
            raise ValueError(
                f"crawl_config pairs with source_type='url' (got source_type={source_type!r}, "
                f"crawl_config={'set' if crawl_config is not None else 'None'})"
            )
        state = _SourceState(
            id=source_id, workspace_id=workspace_id, agent_id=agent_id,
            source_type=source_type, title=title, versions=[version],
            crawl_config=crawl_config,
            # The schedule COLUMNS are written from the same parsed config
            # the jsonb carries — see `api/repository.py::create_source` for
            # why the two must not be allowed to disagree.
            schedule_enabled=bool(crawl_config.get("schedule_enabled")) if crawl_config else False,
            schedule_hours=int(crawl_config.get("schedule_hours", 24)) if crawl_config else 24,
        )
        self._sources[source_id] = state
        self._audit(action="knowledge_source.create", resource_type="knowledge_source", resource_id=source_id, actor_user_id=actor_user_id)
        return self._row(state)

    async def append_source_version(
        self, workspace_id, agent_id, source_id, *, content, qa, actor_user_id, reason, request_id
    ) -> SourceVersionRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            return None
        if state.disabled_at is not None:
            raise SourceDisabledError(f"source {source_id} is disabled")
        next_version = (state.versions[-1].version if state.versions else 0) + 1
        version = SourceVersionRow(
            id=uuid.uuid4(), source_id=source_id, version=next_version, content_sha256=f"sha-{hash(content)}",
            content=content, qa=qa, status="staged", created_by=actor_user_id, created_at=_now(),
        )
        state.versions.append(version)
        state.updated_at = _now()
        self._audit(action="knowledge_source.new_version", resource_type="knowledge_source", resource_id=source_id, actor_user_id=actor_user_id)
        return version

    async def update_source_title(
        self, workspace_id, agent_id, source_id, *, title, actor_user_id, reason, request_id
    ) -> KnowledgeSourceRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            return None
        if state.disabled_at is not None:
            raise SourceDisabledError(f"source {source_id} is disabled")
        state.title = title
        state.updated_at = _now()
        self._audit(action="knowledge_source.update", resource_type="knowledge_source", resource_id=source_id, actor_user_id=actor_user_id)
        return self._row(state)

    async def disable_source(
        self, workspace_id, agent_id, source_id, *, actor_user_id, reason, request_id
    ) -> KnowledgeSourceRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            return None
        if state.disabled_at is not None:
            raise SourceAlreadyDisabledError(f"source {source_id} is already disabled")
        state.disabled_at = _now()
        state.updated_at = _now()
        self._audit(action="knowledge_source.disable", resource_type="knowledge_source", resource_id=source_id, actor_user_id=actor_user_id)
        return self._row(state)

    async def enable_source(
        self, workspace_id, agent_id, source_id, *, actor_user_id, reason, request_id
    ) -> KnowledgeSourceRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            # `None`, not a raise — mirroring disable_source above, which is
            # what every other source method here does (orchestrator ruling
            # 2026-08-30, superseding overview §4a).
            return None
        # CONDITIONAL clear, mirroring api/repository.py::enable_source
        # exactly — see its docstring for why both halves are required.
        # Clearing on a real re-enable stops the source answering from a
        # snapshot nobody re-approved (EXP-0010); NOT clearing on the
        # idempotent path stops an enable of an already-serving source
        # taking it offline.
        if state.disabled_at is not None:
            state.disabled_at = None
            state.active_version_id = None
            state.updated_at = _now()
        # Audited on the idempotent path too, where nothing was written
        # (§16.4) — the no-op still records that somebody acted.
        self._audit(
            action="knowledge_source.enable", resource_type="knowledge_source",
            resource_id=source_id, actor_user_id=actor_user_id,
        )
        return self._row(state)

    async def update_crawl_config(
        self, workspace_id, agent_id, source_id, *, crawl_config, actor_user_id, reason, request_id
    ) -> KnowledgeSourceRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            return None
        if state.disabled_at is not None:
            raise SourceDisabledError(f"source {source_id} is disabled")
        # No version appended, `active_version_id` untouched (§16.2).
        state.crawl_config = crawl_config
        state.schedule_enabled = bool(crawl_config.get("schedule_enabled"))
        state.schedule_hours = int(crawl_config.get("schedule_hours", 24))
        state.updated_at = _now()
        self._audit(
            action="knowledge_source.crawl_config_update", resource_type="knowledge_source",
            resource_id=source_id, actor_user_id=actor_user_id,
        )
        return self._row(state)

    async def get_source(self, workspace_id, agent_id, source_id) -> KnowledgeSourceRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        return self._row(state) if state is not None else None

    async def list_source_versions(self, workspace_id, agent_id, source_id) -> list[SourceVersionRow]:
        state = self._get(workspace_id, agent_id, source_id)
        return list(state.versions) if state is not None else []

    async def get_source_version(self, workspace_id, agent_id, source_id, version_id) -> SourceVersionRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            return None
        return next((v for v in state.versions if v.id == version_id), None)

    def _matches_filters(
        self, state: "_SourceState", *, q: str | None, source_type: str | None, status: str | None
    ) -> bool:
        """The fake's half of §16.3's ONE predicate — the offline twin of
        `api/repository.py::_source_filter_sql`. Kept as a single method
        used by both `list_sources` and `count_sources` for the same
        reason the SQL is built once: a page and a total under different
        predicates is the lying-paginator defect, and a fake that drifted
        from its own count would hide it offline."""
        if source_type is not None and state.source_type != source_type:
            return False
        if status == "active" and not (state.disabled_at is None and state.active_version_id is not None):
            return False
        if status == "disabled" and state.disabled_at is None:
            return False
        if status == "never_trained" and not (
            state.disabled_at is None and state.active_version_id is None
        ):
            return False
        if q is not None:
            needle = q.casefold()
            if needle in state.title.casefold():
                return True
            if state.source_type != "url":
                return False
            seeds = (state.crawl_config or {}).get("seed_urls")
            if not isinstance(seeds, list):
                return False
            return any(needle in str(seed).casefold() for seed in seeds)
        return True

    async def list_sources(
        self, workspace_id, agent_id, *, limit=None, offset=None, q=None, source_type=None, status=None
    ) -> list[KnowledgeSourceRow]:
        rows = [
            self._row(s)
            for s in self._sources.values()
            if s.workspace_id == workspace_id
            and s.agent_id == agent_id
            and self._matches_filters(s, q=q, source_type=source_type, status=status)
        ]
        rows.sort(key=lambda r: (r.created_at, r.id))
        if limit is None and offset is None:
            return rows
        start = offset or 0
        return rows[start : start + limit] if limit is not None else rows[start:]

    async def count_sources(self, workspace_id, agent_id, *, q=None, source_type=None, status=None) -> int:
        return len(
            [
                s
                for s in self._sources.values()
                if s.workspace_id == workspace_id
                and s.agent_id == agent_id
                and self._matches_filters(s, q=q, source_type=source_type, status=status)
            ]
        )

    # --- ingestion / activation (c2 surface 2) --------------------------

    async def create_ingestion_job(
        self,
        workspace_id,
        agent_id,
        source_id,
        *,
        request_id,
        actor_user_id: uuid.UUID | None = None,
        max_attempts: int,
        queue: str,
        inject_failure: bool = False,
    ) -> IngestionJobRow:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            raise SourceNotFoundError(f"source {source_id} not found")
        if state.disabled_at is not None:
            raise SourceDisabledError(f"source {source_id} is disabled")
        existing = next((j for j in state.jobs if j.status in ("queued", "running")), None)
        if existing is not None and existing.status == "running":
            raise IngestionJobConflictError(f"a job is already running for source {source_id}")
        # TASK-0012 (§13.1/§13.5): mirrors the real repository's kind-aware
        # supersession — an open `rescan` row is a conflict here too,
        # never superseded by a train enqueue.
        if existing is not None and existing.kind != "train":
            raise IngestionJobConflictError(f"a rescan job is already open for source {source_id}")
        if not state.versions:
            raise SourceNotFoundError(f"source {source_id} has no version to train")
        latest = state.versions[-1]
        job_id = uuid.uuid4()
        # TASK-0010 (§11.4): supersede-then-insert, matching the real
        # repository's ordering.
        if existing is not None:
            self._replace_job(
                existing.id,
                IngestionJobRow(
                    id=existing.id, source_id=existing.source_id, source_version_id=existing.source_version_id,
                    status="superseded", error=existing.error, started_at=existing.started_at, finished_at=_now(),
                    created_at=existing.created_at, kind=existing.kind, requested_by=existing.requested_by,
                    request_id=existing.request_id, attempt=existing.attempt, max_attempts=existing.max_attempts,
                    queue=existing.queue,
                    superseded_by=job_id, failure_kind=existing.failure_kind, progress=existing.progress,
                    inject_failure=existing.inject_failure,
                ),
            )
        job = IngestionJobRow(
            id=job_id, source_id=source_id, source_version_id=latest.id, status="queued",
            error=None, started_at=None, finished_at=None, created_at=_now(),
            kind="train", requested_by=actor_user_id, request_id=request_id, attempt=1,
            max_attempts=max_attempts, queue=queue, inject_failure=inject_failure,
        )
        state.jobs.append(job)
        return job

    async def enqueue_rescan_job(
        self,
        workspace_id,
        agent_id,
        source_id,
        source_version_id,
        *,
        request_id,
        actor_user_id: uuid.UUID | None = None,
        max_attempts: int,
        queue: str,
    ) -> IngestionJobRow:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            raise SourceNotFoundError(f"source {source_id} not found")
        # §13.1's kind-blind open-job index: at most one open row (either
        # kind) — symmetric with create_ingestion_job's own rule.
        existing = next((j for j in state.jobs if j.status in ("queued", "running")), None)
        if existing is not None:
            raise IngestionJobConflictError(f"a job is already open for source {source_id}")
        job = IngestionJobRow(
            id=uuid.uuid4(), source_id=source_id, source_version_id=source_version_id, status="queued",
            error=None, started_at=None, finished_at=None, created_at=_now(),
            kind="rescan", requested_by=actor_user_id, request_id=request_id, attempt=1,
            max_attempts=max_attempts, queue=queue,
        )
        state.jobs.append(job)
        # §13.5: "audits knowledge_source.rescan_requested {version_id}"
        # — mirrors the asyncpg repository's own enqueue_rescan_job.
        assert actor_user_id is not None, "the rescan route always supplies the requesting admin"
        self._audit(
            action="knowledge_source.rescan_requested", resource_type="knowledge_source",
            resource_id=source_id, actor_user_id=actor_user_id,
            details={"version_id": str(source_version_id)},
        )
        return job

    async def record_parse_result(
        self, version_id, *, content: str, content_sha256: str, job_id, lease_owner: str, now
    ) -> bool:
        for state in self._sources.values():
            for i, v in enumerate(state.versions):
                if v.id != version_id:
                    continue
                if not (v.content == "" and v.status == "staged" and v.blob_id is not None):
                    return False
                job = next((j for j in state.jobs if j.id == job_id), None)
                if job is None or job.lease_owner != lease_owner or job.status != "running":
                    return False
                state.versions[i] = SourceVersionRow(
                    id=v.id, source_id=v.source_id, version=v.version, content_sha256=content_sha256,
                    content=content, qa=v.qa, status=v.status, created_by=v.created_by, created_at=v.created_at,
                    file_name=v.file_name, mime_type=v.mime_type, byte_size=v.byte_size, blob_id=v.blob_id,
                    blob_sha256=v.blob_sha256, scan_status=v.scan_status, scan_engine=v.scan_engine,
                    scan_signature_version=v.scan_signature_version, scanned_at=v.scanned_at,
                )
                return True
        return False

    async def record_scan_result(
        self,
        version_id,
        *,
        scan_status: str,
        scan_engine: str,
        scan_signature_version: str | None,
        scanned_at,
        job_id,
        lease_owner: str,
    ) -> bool:
        for state in self._sources.values():
            for i, v in enumerate(state.versions):
                if v.id != version_id:
                    continue
                job = next((j for j in state.jobs if j.id == job_id), None)
                if job is None or job.lease_owner != lease_owner or job.status != "running":
                    return False
                state.versions[i] = SourceVersionRow(
                    id=v.id, source_id=v.source_id, version=v.version, content_sha256=v.content_sha256,
                    content=v.content, qa=v.qa, status=v.status, created_by=v.created_by, created_at=v.created_at,
                    file_name=v.file_name, mime_type=v.mime_type, byte_size=v.byte_size, blob_id=v.blob_id,
                    blob_sha256=v.blob_sha256, scan_status=scan_status, scan_engine=scan_engine,
                    scan_signature_version=scan_signature_version, scanned_at=scanned_at,
                )
                return True
        return False

    async def get_job(self, workspace_id, agent_id, job_id) -> IngestionJobRow | None:
        for state in self._sources.values():
            if state.workspace_id != workspace_id or state.agent_id != agent_id:
                continue
            for job in state.jobs:
                if job.id == job_id:
                    return job
        return None

    def _replace_job(self, job_id: uuid.UUID, updated: IngestionJobRow) -> None:
        for state in self._sources.values():
            for i, job in enumerate(state.jobs):
                if job.id == job_id:
                    state.jobs[i] = updated
                    return

    async def claim_job(
        self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int, queue: str
    ) -> ClaimedJob | None:
        self.calls.append("claim_job")
        for state in self._sources.values():
            for i, job in enumerate(state.jobs):
                if job.id != job_id:
                    continue
                if job.status not in ("queued", "running"):
                    return None
                if job.queue != queue:
                    # TASK-0010 group (b2): a claimant never claims across
                    # queues, even by id — matches the real repository's
                    # `claim_job`.
                    return None
                claimed = IngestionJobRow(
                    id=job.id, source_id=job.source_id, source_version_id=job.source_version_id,
                    status="running", error=None, started_at=_now(), finished_at=None, created_at=job.created_at,
                    kind=job.kind, requested_by=job.requested_by, request_id=job.request_id, attempt=job.attempt,
                    max_attempts=job.max_attempts, queue=job.queue, lease_owner=lease_owner,
                    failure_kind=job.failure_kind, progress=job.progress, inject_failure=job.inject_failure,
                )
                state.jobs[i] = claimed
                return ClaimedJob(job=claimed, workspace_id=state.workspace_id, agent_id=state.agent_id)
        return None

    async def mark_job_failed(
        self, job_id, *, error, failure_kind, actor_user_id, request_id, lease_owner,
        extra_audit_events=None,
    ) -> bool:
        # P-M2 (carry-forward 8a): `extra_audit_events` is the Protocol's
        # TASK-0012 §13.4 trailing parameter (the malware-flagged branch's
        # own extra event, same transaction as the failure). The fake had
        # silently lost it — INV-API-0002 now pins the signature.
        for state in self._sources.values():
            for i, job in enumerate(state.jobs):
                if job.id == job_id:
                    state.jobs[i] = IngestionJobRow(
                        id=job.id, source_id=job.source_id, source_version_id=job.source_version_id,
                        status="failed", error=error, started_at=job.started_at, finished_at=_now(), created_at=job.created_at,
                        kind=job.kind, requested_by=job.requested_by, request_id=job.request_id, attempt=job.attempt,
                        max_attempts=job.max_attempts, queue=job.queue, failure_kind=failure_kind, progress=job.progress,
                        inject_failure=job.inject_failure,
                    )
                    self._audit(action="knowledge.train_failed", resource_type="knowledge_source", resource_id=job.source_id, actor_user_id=actor_user_id)
                    for spec in extra_audit_events or []:
                        self._audit(
                            action=spec.action, resource_type="knowledge_source", resource_id=job.source_id,
                            actor_user_id=actor_user_id,
                        )
                    return True
        return False

    async def mark_job_succeeded(
        self, job_id, *, lease_owner, actor_user_id, request_id, audit_events
    ) -> bool:
        # TASK-0011 (§12.4): this fake's job storage is per-source
        # (`_SourceState.jobs`) — a `blob_reconcile` row (`source_id
        # NULL`) has no source to be stored under, so it is never
        # tracked here at all. No route-level test in this suite
        # dispatches a `blob_reconcile` job (there is no HTTP route for
        # it), so `False` (not found -> lease not held) is the correct,
        # never-exercised-for-real answer; the real lease-guarded
        # transaction is proven against Postgres in
        # tests/api/test_blob_reconciler.py.
        for state in self._sources.values():
            for i, job in enumerate(state.jobs):
                if job.id == job_id:
                    state.jobs[i] = IngestionJobRow(
                        id=job.id, source_id=job.source_id, source_version_id=job.source_version_id,
                        status="succeeded", error=job.error, started_at=job.started_at, finished_at=_now(),
                        created_at=job.created_at, kind=job.kind, requested_by=job.requested_by,
                        request_id=job.request_id, attempt=job.attempt, max_attempts=job.max_attempts,
                        queue=job.queue, failure_kind=job.failure_kind, progress=job.progress,
                        inject_failure=job.inject_failure,
                    )
                    for spec in audit_events:
                        self._audit(
                            action=spec.action, resource_type="ingestion_job", resource_id=job_id,
                            actor_user_id=actor_user_id,
                        )
                    return True
        return False

    async def stage_chunks(self, source_version_id, chunks, *, workspace_id, agent_id, source_id) -> None:
        self.calls.append("stage_chunks")
        for ordinal, text, embedding in chunks:
            self._chunks.append(
                _Chunk(id=uuid.uuid4(), source_id=source_id, source_version_id=source_version_id, ordinal=ordinal, text=text, embedding=embedding)
            )

    async def copy_chunks(self, workspace_id, agent_id, source_id, *, from_version_id, to_version_id) -> None:
        for chunk in [c for c in self._chunks if c.source_version_id == from_version_id]:
            self._chunks.append(
                _Chunk(id=uuid.uuid4(), source_id=source_id, source_version_id=to_version_id, ordinal=chunk.ordinal, text=chunk.text, embedding=chunk.embedding)
            )

    async def activate_version(
        self, workspace_id, source_id, version_id, *, expected_previous, actor_user_id, request_id, job_id, lease_owner
    ) -> bool:
        self.calls.append("activate_version")
        state = self._sources.get(source_id)
        if state is None or state.workspace_id != workspace_id:
            return False
        if state.disabled_at is not None:
            return False
        if state.active_version_id != expected_previous:
            return False
        # TASK-0010 (§11.2): guarded exactly like the real repository —
        # a lease-losing caller (job_id/lease_owner mismatch) never
        # activates, even if the CAS itself would have succeeded.
        job = next((j for j in state.jobs if j.id == job_id), None)
        if job is None or job.lease_owner != lease_owner or job.status != "running":
            return False
        for i, v in enumerate(state.versions):
            if v.id == expected_previous:
                state.versions[i] = SourceVersionRow(
                    id=v.id, source_id=v.source_id, version=v.version, content_sha256=v.content_sha256,
                    content=v.content, qa=v.qa, status="superseded", created_by=v.created_by, created_at=v.created_at,
                )
            if v.id == version_id:
                state.versions[i] = SourceVersionRow(
                    id=v.id, source_id=v.source_id, version=v.version, content_sha256=v.content_sha256,
                    content=v.content, qa=v.qa, status="active", created_by=v.created_by, created_at=v.created_at,
                )
        state.active_version_id = version_id
        state.updated_at = _now()
        for i, j in enumerate(state.jobs):
            if j.id == job_id:
                state.jobs[i] = IngestionJobRow(
                    id=j.id, source_id=j.source_id, source_version_id=j.source_version_id,
                    status="succeeded", error=None, started_at=j.started_at, finished_at=_now(), created_at=j.created_at,
                    kind=j.kind, requested_by=j.requested_by, request_id=j.request_id, attempt=j.attempt,
                    max_attempts=j.max_attempts, queue=j.queue, failure_kind=j.failure_kind, progress=j.progress,
                    inject_failure=j.inject_failure,
                )
        self._audit(action="knowledge.train", resource_type="knowledge_source", resource_id=source_id, actor_user_id=actor_user_id)
        return True

    # --- retrieval preview (c2 surface 3) -------------------------------

    async def retrieve(self, workspace_id, agent_id, embedding, *, limit) -> list[RetrievedChunkRow]:
        candidates: list[RetrievedChunkRow] = []
        for state in self._sources.values():
            if state.workspace_id != workspace_id or state.agent_id != agent_id:
                continue
            if state.disabled_at is not None or state.active_version_id is None:
                continue
            for chunk in self._chunks:
                if chunk.source_version_id != state.active_version_id:
                    continue
                # §15.4, spelled the same way the SQL spells it: a chunk
                # with no page is always admitted (text/qa/file), a chunk
                # with a page only when that page version is a member of
                # the ACTIVE snapshot. `tombstoned_at` is deliberately not
                # consulted — membership is the sole authority.
                if chunk.page_version_id is not None and (
                    state.active_version_id,
                    chunk.page_version_id,
                ) not in self._members:
                    continue
                distance = _cosine_distance(embedding, chunk.embedding)
                page_version = (
                    None if chunk.page_version_id is None else self._page_versions.get(chunk.page_version_id)
                )
                page = None if page_version is None else self._pages.get(page_version.page_id)
                candidates.append(
                    RetrievedChunkRow(
                        chunk_id=chunk.id, source_id=chunk.source_id, source_version_id=chunk.source_version_id,
                        ordinal=chunk.ordinal, text=chunk.text, distance=distance,
                        page_canonical_url=None if page is None else page.canonical_url,
                        page_version_id=None if page_version is None else page_version.id,
                        page_fetched_at=None if page_version is None else page_version.fetched_at,
                    )
                )
        candidates.sort(key=lambda c: c.distance)
        return candidates[:limit]

    # --- TASK-0015: URL snapshot model (§15.1-§15.4, §15.9, ADR 0042) ---

    async def upsert_page(
        self, workspace_id, agent_id, source_id, *, canonical_url: str, now: datetime
    ) -> PageRow:
        existing = next(
            (p for p in self._pages.values() if p.source_id == source_id and p.canonical_url == canonical_url),
            None,
        )
        if existing is not None:
            # Idempotent, and first_seen_at is NOT refreshed — the real
            # ON CONFLICT DO UPDATE never touches it either (§15.2).
            return existing
        page = PageRow(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            agent_id=agent_id,
            source_id=source_id,
            canonical_url=canonical_url,
            first_seen_at=now,
            tombstoned_at=None,
        )
        self._pages[page.id] = page
        return page

    async def get_active_page_version(self, source_id, *, canonical_url: str) -> PageVersionRow | None:
        state = self._sources.get(source_id)
        if state is None or state.active_version_id is None:
            return None
        page = next(
            (p for p in self._pages.values() if p.source_id == source_id and p.canonical_url == canonical_url),
            None,
        )
        if page is None:
            return None
        for source_version_id, page_version_id in self._members:
            if source_version_id != state.active_version_id:
                continue
            version = self._page_versions.get(page_version_id)
            if version is not None and version.page_id == page.id:
                return version
        # None, never an exception: "this page has no active version" is an
        # ordinary crawl outcome, and the real repository returns None too.
        return None

    async def insert_page_version(
        self, page_id, *, fetched_at: datetime, http_status: int, content_sha256: str, content: str, byte_size: int
    ) -> PageVersionRow:
        version = PageVersionRow(
            id=uuid.uuid4(),
            page_id=page_id,
            fetched_at=fetched_at,
            http_status=http_status,
            content_sha256=content_sha256,
            content=content,
            byte_size=byte_size,
        )
        self._page_versions[version.id] = version
        return version

    async def add_snapshot_member(self, source_version_id, page_version_id, *, ordinal: int) -> None:
        self._members.add((source_version_id, page_version_id))

    async def copy_chunks_by_reference(self, source_version_id, page_version_id) -> int:
        state = next(
            (s for s in self._sources.values() if any(v.id == source_version_id for v in s.versions)), None
        )
        if state is None or state.active_version_id is None:
            return 0
        source = [
            c
            for c in self._chunks
            if c.source_version_id == state.active_version_id and c.page_version_id == page_version_id
        ]
        highest = max(
            (c.ordinal for c in self._chunks if c.source_version_id == source_version_id), default=-1
        )
        for offset, chunk in enumerate(sorted(source, key=lambda c: c.ordinal), start=1):
            self._chunks.append(
                _Chunk(
                    id=uuid.uuid4(),
                    source_id=chunk.source_id,
                    source_version_id=source_version_id,
                    ordinal=highest + offset,
                    text=chunk.text,
                    # The SAME list object's values, copied — no embedder
                    # is constructed here any more than one is in SQL.
                    embedding=list(chunk.embedding),
                    page_version_id=chunk.page_version_id,
                )
            )
        return len(source)

    async def record_sync_outcome(self, source_id, *, now: datetime, ok: bool, error, schedule_hours: int) -> None:
        state = self._sources.get(source_id)
        if state is None:
            return
        if ok:
            state.consecutive_sync_failures = 0
            state.last_sync_error = None
            state.next_sync_at = now + timedelta(hours=schedule_hours)
            return
        state.consecutive_sync_failures += 1
        state.last_sync_error = error
        # §15.9: 1h, 4h, then 24h for the 3rd failure and every one after —
        # min(n, 3), not n, so a 4th failure does not index off the end.
        backoff = (1, 4, 24)[min(state.consecutive_sync_failures, 3) - 1]
        state.next_sync_at = now + timedelta(hours=backoff)

    async def enqueue_agent_syncs(
        self, workspace_id, agent_id, *, max_attempts: int, queue: str, requested_by, request_id: str
    ) -> AgentSyncEnqueueResult:
        enqueued: list[uuid.UUID] = []
        already_queued: list[uuid.UUID] = []
        for state in sorted(self._sources.values(), key=lambda s: s.created_at):
            if state.workspace_id != workspace_id or state.agent_id != agent_id:
                continue
            # §15.6's eligibility, matching the SQL: url + not disabled.
            # schedule_enabled is NOT consulted — that gates the nightly
            # sweep, not an admin asking for a sync by hand.
            if state.source_type != "url" or state.disabled_at is not None:
                continue
            if any(j.status in ("queued", "running") for j in state.jobs):
                already_queued.append(state.id)
                continue
            job = IngestionJobRow(
                id=uuid.uuid4(),
                source_id=state.id,
                source_version_id=None,
                status="queued",
                error=None,
                started_at=None,
                finished_at=None,
                created_at=_now(),
                max_attempts=max_attempts,
                queue=queue,
                kind="source_sync",
                requested_by=requested_by,
            )
            state.jobs.append(job)
            enqueued.append(job.id)
        # One row per REQUEST, targeting the agent — never one per
        # enqueued job. Same shape and same count as the real repository's
        # write_audit_event call, so a route test that counts audit rows
        # offline counts the same number live.
        self._audit(
            action="knowledge_source.sync_requested",
            resource_type="agent",
            resource_id=agent_id,
            actor_user_id=requested_by,
            details={"enqueued_count": len(enqueued), "already_queued_count": len(already_queued)},
        )
        return AgentSyncEnqueueResult(enqueued=enqueued, already_queued=already_queued)

    async def get_source_sync_state(self, workspace_id, agent_id, source_id) -> SourceSyncStateRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            return None
        page_count = sum(1 for sv, _pv in self._members if sv == state.active_version_id)
        tombstoned = sum(
            1 for p in self._pages.values() if p.source_id == source_id and p.tombstoned_at is not None
        )
        return SourceSyncStateRow(
            source_id=state.id,
            source_type=state.source_type,
            active_version_id=state.active_version_id,
            disabled_at=state.disabled_at,
            schedule_enabled=state.schedule_enabled,
            schedule_hours=state.schedule_hours,
            next_sync_at=state.next_sync_at,
            last_sync_error=state.last_sync_error,
            consecutive_sync_failures=state.consecutive_sync_failures,
            page_count=page_count,
            tombstoned_count=tombstoned,
        )

    async def tombstone_pages_absent_from(self, source_id, source_version_id, *, now: datetime) -> int:
        member_pages = {
            self._page_versions[pv].page_id
            for sv, pv in self._members
            if sv == source_version_id and pv in self._page_versions
        }
        tombstoned = 0
        for page_id, page in list(self._pages.items()):
            if page.source_id != source_id:
                continue
            if page.id in member_pages:
                if page.tombstoned_at is not None:
                    self._pages[page_id] = replace(page, tombstoned_at=None)
                continue
            if page.tombstoned_at is None:
                self._pages[page_id] = replace(page, tombstoned_at=now)
                tombstoned += 1
        return tombstoned

    async def record_job_progress(self, job_id, *, progress: dict[str, object], lease_owner: str) -> bool:
        for state in self._sources.values():
            for index, job in enumerate(state.jobs):
                if job.id != job_id:
                    continue
                # Exactly heartbeat_job's guard: holder + running, or the
                # write does not land. A fake that is more permissive here
                # would let .3's offline tests believe a lost-lease worker
                # can still report progress.
                if job.lease_owner != lease_owner or job.status != "running":
                    return False
                state.jobs[index] = replace(job, progress=dict(progress))
                return True
        return False

    async def stage_page_chunks(
        self, source_version_id, page_version_id, chunks, *, workspace_id, agent_id, source_id
    ) -> int:
        if not chunks:
            return 0
        # Ordinals assigned here, appended after the snapshot's current
        # maximum — the same rule the SQL follows, so a caller cannot come
        # to depend on offline numbering the database would not reproduce.
        highest = max(
            (c.ordinal for c in self._chunks if c.source_version_id == source_version_id), default=-1
        )
        for offset, (text, embedding) in enumerate(chunks, start=1):
            self._chunks.append(
                _Chunk(
                    id=uuid.uuid4(),
                    source_id=source_id,
                    source_version_id=source_version_id,
                    ordinal=highest + offset,
                    text=text,
                    embedding=list(embedding),
                    page_version_id=page_version_id,
                )
            )
        return len(chunks)

    # --- TASK-0011: file storage foundation (§12, ADR 0039) -------------

    async def reserve_blob(
        self, workspace_id, agent_id, *, expected_bytes: int, content_type: str, quota_bytes: int
    ) -> BlobRow:
        storage = self._workspace_storage.setdefault(
            workspace_id, {"used_bytes": 0, "quota_bytes": quota_bytes}
        )
        if storage["used_bytes"] + expected_bytes > storage["quota_bytes"]:
            raise StorageQuotaExceededError(f"workspace {workspace_id} over quota")
        blob_id = uuid.uuid4()
        storage["used_bytes"] += expected_bytes
        blob = BlobRow(
            id=blob_id,
            workspace_id=workspace_id,
            agent_id=agent_id,
            source_version_id=None,
            key=f"{blob_id.hex[:2]}/{blob_id}",
            expected_bytes=expected_bytes,
            actual_bytes=None,
            sha256=None,
            content_type=content_type,
            state="reserved",
            created_at=_now(),
            finalized_at=None,
        )
        self._blobs[blob_id] = blob
        return blob

    async def mark_blob_written(self, blob_id, *, actual_bytes: int, sha256: str) -> BlobRow:
        blob = self._blobs.get(blob_id)
        if blob is None or blob.state != "reserved":
            raise BlobNotAvailableError(f"blob {blob_id} is not reserved")
        updated = BlobRow(
            id=blob.id, workspace_id=blob.workspace_id, agent_id=blob.agent_id,
            source_version_id=blob.source_version_id, key=blob.key, expected_bytes=blob.expected_bytes,
            actual_bytes=actual_bytes, sha256=sha256, content_type=blob.content_type, state="written",
            created_at=blob.created_at, finalized_at=blob.finalized_at,
        )
        self._blobs[blob_id] = updated
        return updated

    async def release_blob(
        self, blob_id, *, reason_kind: str, byte_size: int, mime_declared: str, actor_user_id, request_id: str
    ) -> None:
        blob = self._blobs.get(blob_id)
        if blob is None:
            raise BlobNotAvailableError(f"blob {blob_id} not found")
        storage = self._workspace_storage.setdefault(blob.workspace_id, {"used_bytes": 0, "quota_bytes": 0})
        storage["used_bytes"] -= blob.expected_bytes
        self._blobs[blob_id] = BlobRow(
            id=blob.id, workspace_id=blob.workspace_id, agent_id=blob.agent_id,
            source_version_id=blob.source_version_id, key=blob.key, expected_bytes=blob.expected_bytes,
            actual_bytes=blob.actual_bytes, sha256=blob.sha256, content_type=blob.content_type, state="deleted",
            created_at=blob.created_at, finalized_at=blob.finalized_at,
        )
        self._audit(
            action="knowledge_source.upload_refused", resource_type="knowledge_blob", resource_id=blob_id,
            actor_user_id=actor_user_id,
            details={"reason_kind": reason_kind, "byte_size": byte_size, "mime_declared": mime_declared},
        )

    def _finalize_blob(self, blob_id, version_id) -> BlobRow:
        blob = self._blobs.get(blob_id)
        if blob is None or blob.state != "written":
            raise BlobNotAvailableError(f"blob {blob_id} is not written")
        storage = self._workspace_storage.setdefault(blob.workspace_id, {"used_bytes": 0, "quota_bytes": 0})
        storage["used_bytes"] += (blob.actual_bytes or 0) - blob.expected_bytes
        updated = BlobRow(
            id=blob.id, workspace_id=blob.workspace_id, agent_id=blob.agent_id, source_version_id=version_id,
            key=blob.key, expected_bytes=blob.expected_bytes, actual_bytes=blob.actual_bytes, sha256=blob.sha256,
            content_type=blob.content_type, state="finalized", created_at=blob.created_at, finalized_at=_now(),
        )
        self._blobs[blob_id] = updated
        return updated

    async def finalize_file_source(
        self, workspace_id, agent_id, *, blob_id, title: str, file_name: str, mime_type: str,
        actor_user_id, reason, request_id: str, rename: "Callable[[], Awaitable[None]]",
    ) -> KnowledgeSourceRow:
        blob = self._blobs.get(blob_id)
        if blob is None or blob.state != "written":
            raise BlobNotAvailableError(f"blob {blob_id} is not written")
        source_id = uuid.uuid4()
        version_id = uuid.uuid4()
        version = SourceVersionRow(
            id=version_id, source_id=source_id, version=1, content_sha256=_EMPTY_SHA256, content="",
            qa=None, status="staged", created_by=actor_user_id, created_at=_now(),
            file_name=file_name, mime_type=mime_type, byte_size=blob.actual_bytes, blob_id=blob_id,
            blob_sha256=blob.sha256, scan_status="pending", scan_engine=None,
        )
        state = _SourceState(
            id=source_id, workspace_id=workspace_id, agent_id=agent_id, source_type="file", title=title,
            versions=[version],
        )
        self._sources[source_id] = state
        self._finalize_blob(blob_id, version_id)
        self._audit(
            action="knowledge_source.upload", resource_type="knowledge_source", resource_id=source_id,
            actor_user_id=actor_user_id,
        )
        await rename()
        return self._row(state)

    async def finalize_file_version(
        self, workspace_id, agent_id, source_id, *, blob_id, file_name: str, mime_type: str,
        actor_user_id, reason, request_id: str, rename: "Callable[[], Awaitable[None]]",
    ) -> SourceVersionRow | None:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            return None
        if state.disabled_at is not None:
            raise SourceDisabledError(f"source {source_id} is disabled")
        blob = self._blobs.get(blob_id)
        if blob is None or blob.state != "written":
            raise BlobNotAvailableError(f"blob {blob_id} is not written")
        next_version = (state.versions[-1].version if state.versions else 0) + 1
        version_id = uuid.uuid4()
        version = SourceVersionRow(
            id=version_id, source_id=source_id, version=next_version, content_sha256=_EMPTY_SHA256, content="",
            qa=None, status="staged", created_by=actor_user_id, created_at=_now(),
            file_name=file_name, mime_type=mime_type, byte_size=blob.actual_bytes, blob_id=blob_id,
            blob_sha256=blob.sha256, scan_status="pending", scan_engine=None,
        )
        state.versions.append(version)
        state.updated_at = _now()
        self._finalize_blob(blob_id, version_id)
        self._audit(
            action="knowledge_source.upload", resource_type="knowledge_source", resource_id=source_id,
            actor_user_id=actor_user_id,
        )
        await rename()
        return version

    async def get_blob(self, workspace_id, agent_id, blob_id) -> BlobRow | None:
        blob = self._blobs.get(blob_id)
        if blob is None or blob.workspace_id != workspace_id or blob.agent_id != agent_id:
            return None
        return blob

    async def begin_download(
        self, workspace_id, agent_id, source_id, version_id, *, actor_user_id, request_id: str
    ) -> tuple[SourceVersionRow, BlobRow]:
        state = self._get(workspace_id, agent_id, source_id)
        if state is None:
            raise SourceNotFoundError(f"source {source_id} not found")
        version = next((v for v in state.versions if v.id == version_id), None)
        if version is None:
            raise SourceNotFoundError(f"version {version_id} not found")
        blob = self._blobs.get(version.blob_id) if version.blob_id is not None else None
        if blob is None:
            raise BlobNotAvailableError(f"version {version_id} has no available blob")
        if blob.state != "finalized":
            raise BlobNotAvailableError(f"blob for version {version_id} is not finalized")
        # TASK-0012 (§13.6): a flagged version's bytes are withheld,
        # audited `knowledge_source.download_refused` instead of
        # `knowledge_source.download` — mirrors the asyncpg repository's
        # own `begin_download` extension exactly.
        if version.scan_status == "flagged":
            self._audit(
                action="knowledge_source.download_refused", resource_type="knowledge_source",
                resource_id=source_id, actor_user_id=actor_user_id,
                details={"version_id": str(version_id), "reason_kind": "malware_flagged"},
            )
            raise BlobNotAvailableError(f"version {version_id} is flagged")
        self._audit(
            action="knowledge_source.download", resource_type="knowledge_source", resource_id=source_id,
            actor_user_id=actor_user_id,
            details={"version_id": str(version_id), "byte_size": blob.actual_bytes or 0},
        )
        return version, blob

    async def agent_storage_summary(self, workspace_id, agent_id) -> AgentStorageSummary:
        finalized = [
            b for b in self._blobs.values()
            if b.workspace_id == workspace_id and b.agent_id == agent_id and b.state == "finalized"
        ]
        return AgentStorageSummary(
            finalized_bytes=sum(b.actual_bytes or 0 for b in finalized), version_count=len(finalized)
        )

    async def workspace_storage_summary(self, workspace_id, *, readable_agent_ids: list[uuid.UUID]) -> WorkspaceStorageSummary:
        storage = self._workspace_storage.get(workspace_id, {"used_bytes": 0, "quota_bytes": 0})
        all_finalized = [b for b in self._blobs.values() if b.workspace_id == workspace_id and b.state == "finalized"]
        finalized_bytes = sum(b.actual_bytes or 0 for b in all_finalized)
        by_agent: list[AgentStorageSummary] = []
        for agent_id in readable_agent_ids:
            agent_blobs = [b for b in all_finalized if b.agent_id == agent_id]
            if not agent_blobs:
                continue
            by_agent.append(
                AgentStorageSummary(
                    finalized_bytes=sum(b.actual_bytes or 0 for b in agent_blobs),
                    version_count=len(agent_blobs),
                    agent_id=agent_id,
                )
            )
        return WorkspaceStorageSummary(
            used_bytes=storage["used_bytes"], quota_bytes=storage["quota_bytes"],
            finalized_bytes=finalized_bytes, by_agent=by_agent,
        )

    async def enqueue_blob_reconcile(
        self, *, requested_by, queue: str, max_attempts: int, workspace_id: uuid.UUID | None
    ) -> uuid.UUID | None:
        if any(j.status in ("queued", "running") for j in self._reconcile_jobs.values()):
            return None
        job_id = uuid.uuid4()
        # TASK-0011 (g) fix (EXP-0012 class): same `progress` encoding as the asyncpg
        # implementation — see that method's docstring in api/repository.py.
        progress = {"workspace_id": str(workspace_id)} if workspace_id is not None else {}
        self._reconcile_jobs[job_id] = IngestionJobRow(
            id=job_id,
            # IngestionJobRow.source_id is deliberately left `uuid.UUID`
            # (not widened to `| None`) in TASK-0011 — see that field's
            # own docstring in api/repository.py for why. A real
            # blob_reconcile row genuinely carries source_id=None at
            # runtime (Python does not enforce dataclass field types).
            source_id=None,  # type: ignore[arg-type]
            source_version_id=None, status="queued", error=None, started_at=None,
            finished_at=None, created_at=_now(), kind="blob_reconcile", requested_by=requested_by,
            request_id=None, attempt=1, max_attempts=max_attempts, queue=queue, progress=progress,
        )
        return job_id

    async def list_stale_unfinalized_blobs(
        self, *, older_than_seconds: int, limit: int, now, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]:
        cutoff = now.timestamp() - older_than_seconds
        candidates = [
            b for b in self._blobs.values()
            if b.state in ("reserved", "written") and b.created_at.timestamp() < cutoff
            and (workspace_id is None or b.workspace_id == workspace_id)
        ]
        candidates.sort(key=lambda b: b.created_at)
        return candidates[:limit]

    async def list_finalized_blobs(
        self, *, limit: int, after_id: uuid.UUID | None, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]:
        candidates = sorted(
            (
                b for b in self._blobs.values()
                if b.state == "finalized" and (workspace_id is None or b.workspace_id == workspace_id)
            ),
            key=lambda b: str(b.id),
        )
        if after_id is not None:
            candidates = [b for b in candidates if str(b.id) > str(after_id)]
        return candidates[:limit]

    async def mark_blob_deleted_and_release(self, blob_id) -> bool:
        blob = self._blobs.get(blob_id)
        if blob is None or blob.state not in ("reserved", "written"):
            return False
        storage = self._workspace_storage.setdefault(blob.workspace_id, {"used_bytes": 0, "quota_bytes": 0})
        storage["used_bytes"] -= blob.expected_bytes
        self._blobs[blob_id] = BlobRow(
            id=blob.id, workspace_id=blob.workspace_id, agent_id=blob.agent_id,
            source_version_id=blob.source_version_id, key=blob.key, expected_bytes=blob.expected_bytes,
            actual_bytes=blob.actual_bytes, sha256=blob.sha256, content_type=blob.content_type, state="deleted",
            created_at=blob.created_at, finalized_at=blob.finalized_at,
        )
        return True

    async def mark_blob_orphaned(self, blob_id) -> bool:
        blob = self._blobs.get(blob_id)
        if blob is None or blob.state != "finalized":
            return False
        self._blobs[blob_id] = BlobRow(
            id=blob.id, workspace_id=blob.workspace_id, agent_id=blob.agent_id,
            source_version_id=blob.source_version_id, key=blob.key, expected_bytes=blob.expected_bytes,
            actual_bytes=blob.actual_bytes, sha256=blob.sha256, content_type=blob.content_type, state="orphaned",
            created_at=blob.created_at, finalized_at=blob.finalized_at,
        )
        return True

    # ------------------------------------------------------------------
    # TASK-0016.3 (§16.5, orchestrator ruling 2026-08-30). APPENDED at the
    # end of the class, not beside `create_ingestion_job`, because another
    # subtask is editing the rest of this file concurrently.
    # ------------------------------------------------------------------

    async def enqueue_bulk_train(
        self, workspace_id, agent_id, source_id, *, actor_user_id, reason, request_id,
        max_attempts, queue,
    ) -> IngestionJobRow:
        """Mirrors the asyncpg `enqueue_bulk_train`: the SAME enqueue
        `create_ingestion_job` performs, plus ONE
        `knowledge_source.train_requested` audit event — and every refusal
        raises BEFORE that write, so a source reported `skipped` or
        `not_found` leaves no event behind.

        Delegates the enqueue rather than restating it, so §11.4's
        supersede-then-insert rule and the three refusals cannot drift
        between this method and the one bulk is specified to reuse."""
        job = await self.create_ingestion_job(
            workspace_id,
            agent_id,
            source_id,
            request_id=request_id,
            actor_user_id=actor_user_id,
            max_attempts=max_attempts,
            queue=queue,
        )
        self._audit(
            action="knowledge_source.train_requested",
            resource_type="knowledge_source",
            resource_id=source_id,
            actor_user_id=actor_user_id,
        )
        return job

    # ------------------------------------------------------------------
    # Harness batch unit [P-E2E]. Appended — see the Protocol declaration
    # in api/repository.py. Same predicate (title ends with the suffix),
    # same scope rule, same accounting (`blob_accounted_bytes`), same
    # "objects deleted before the ledger write is final" ordering.
    # ------------------------------------------------------------------

    async def prune_sources_by_title_suffix(
        self, *, title_suffix, workspace_id, delete_objects: "Callable[[Sequence[str]], Awaitable[None]]"
    ) -> PruneResult:
        if not title_suffix.strip():
            raise ValueError("title_suffix must not be blank: a blank suffix matches every title")
        matched = [
            s for s in self._sources.values()
            if s.title.endswith(title_suffix) and (workspace_id is None or s.workspace_id == workspace_id)
        ]
        if not matched:
            return PruneResult(source_ids=(), blob_keys=(), released_bytes_by_workspace={})
        source_ids = {s.id for s in matched}
        version_ids = {v.id for s in matched for v in s.versions}
        referenced_blob_ids = {v.blob_id for s in matched for v in s.versions if v.blob_id is not None}
        blobs = [
            b for b in self._blobs.values()
            if b.source_version_id in version_ids or b.id in referenced_blob_ids
        ]
        released: dict[uuid.UUID, int] = {}
        for b in blobs:
            released[b.workspace_id] = released.get(b.workspace_id, 0) + blob_accounted_bytes(
                b.state, b.expected_bytes, b.actual_bytes
            )
        for ws, released_bytes in released.items():
            self._workspace_storage.setdefault(ws, {"used_bytes": 0, "quota_bytes": 0})["used_bytes"] -= released_bytes
        # The cascade the real schema performs: versions/jobs live on the
        # source state; chunks, pages, page versions and snapshot members
        # are keyed off the source / its versions.
        self._chunks = [c for c in self._chunks if c.source_id not in source_ids]
        pages_gone = {pid for pid, page in self._pages.items() if page.source_id in source_ids}
        for pid in pages_gone:
            del self._pages[pid]
        self._page_versions = {pvid: pv for pvid, pv in self._page_versions.items() if pv.page_id not in pages_gone}
        self._members = {(svid, pvid) for (svid, pvid) in self._members if svid not in version_ids}
        for s in matched:
            del self._sources[s.id]
        for b in blobs:
            del self._blobs[b.id]
        keys = tuple(b.key for b in blobs)
        await delete_objects(keys)
        return PruneResult(
            source_ids=tuple(s.id for s in matched), blob_keys=keys, released_bytes_by_workspace=released
        )

    # ------------------------------------------------------------------
    # P-M2 / INV-API-0002 (carry-forward 8a): the Protocol surface this
    # KNOWLEDGE fake deliberately does not model — agent lifecycle, agent
    # config, membership listing, the durable worker's claim/heartbeat,
    # and the sync scheduler's due-set enqueue. Each is declared with the
    # Protocol's exact signature so a parameter added or renamed on the
    # real repository fails `test_fake_repository_matches_protocol.py`
    # here too, and each raises rather than returning a plausible value:
    # a route test that reaches one of these through this fake is using
    # the wrong double (the agent-route modules carry their own
    # `_FakeRepository`), and must say so loudly, not pass by accident.
    # ------------------------------------------------------------------

    def _not_modelled(self, name: str) -> NotImplementedError:
        return NotImplementedError(
            f"FakeKnowledgeRepository does not model {name!r}; agent-lifecycle/config/membership "
            "surfaces are covered by the per-module _FakeRepository doubles in tests/api "
            "(e.g. test_agent_config_and_lifecycle.py); the worker claim/heartbeat loop and the "
            "sync due-set have no offline double at all — they are proven against the compose "
            "Postgres (@pytest.mark.infra: tests/api/test_ingestion_worker.py, "
            "test_ingestion_jobs_durable.py, test_sync_backoff_and_due_set.py)"
        )

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        raise self._not_modelled("list_memberships_for_user")

    async def create_agent(
        self, workspace_id: uuid.UUID, *, name: str, actor_user_id: uuid.UUID, reason: str | None, request_id: str
    ) -> AgentRow:
        raise self._not_modelled("create_agent")

    async def rename_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow:
        raise self._not_modelled("rename_agent")

    async def duplicate_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow:
        raise self._not_modelled("duplicate_agent")

    async def set_agent_status(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        expected_current_status: str,
        new_status: str,
        action: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow | None:
        raise self._not_modelled("set_agent_status")

    async def get_draft_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        raise self._not_modelled("get_draft_config")

    async def get_active_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        raise self._not_modelled("get_active_config")

    async def list_config_versions(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> list[AgentConfigVersionRow]:
        raise self._not_modelled("list_config_versions")

    async def upsert_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        instructions: str,
        model_id: str,
        temperature: float,
        guardrails: dict[str, Any],
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow:
        raise self._not_modelled("upsert_draft_config")

    async def publish_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow | None:
        raise self._not_modelled("publish_draft_config")

    async def claim_next_job(self, *, lease_owner: str, lease_seconds: int, queue: str) -> ClaimedJob | None:
        raise self._not_modelled("claim_next_job")

    async def heartbeat_job(self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int) -> bool:
        raise self._not_modelled("heartbeat_job")

    async def enqueue_due_source_syncs(
        self, *, now: datetime, max_attempts: int, queue: str, requested_by: uuid.UUID
    ) -> int:
        raise self._not_modelled("enqueue_due_source_syncs")


_EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _cosine_distance(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a)) or 1.0
    norm_b = math.sqrt(sum(y * y for y in b)) or 1.0
    return 1.0 - dot / (norm_a * norm_b)
