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
from dataclasses import dataclass, field
from datetime import datetime, timezone

from enterprise_support_agent.api.repository import (
    AgentRow,
    ClaimedJob,
    IngestionJobConflictError,
    IngestionJobRow,
    JobSummary,
    KnowledgeSourceRow,
    MembershipRow,
    RetrievedChunkRow,
    SourceAlreadyDisabledError,
    SourceDisabledError,
    SourceNotFoundError,
    SourceVersionRow,
    VersionSummary,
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


class FakeKnowledgeRepository:
    def __init__(self, *, agents: list[AgentRow], memberships: list[MembershipRow]) -> None:
        self._agents = {a.id: a for a in agents}
        self._memberships = {(m.workspace_id, m.user_id): m for m in memberships}
        self._sources: dict[uuid.UUID, _SourceState] = {}
        self._chunks: list[_Chunk] = []
        self.audit_events: list[dict[str, object]] = []
        # TASK-0010 group (c): call log the worker-mode route tests assert
        # against — a worker-mode `POST .../train` must construct/run no
        # stage code, so `claim_job`/`stage_chunks`/`activate_version`
        # (the pipeline's actual work) must never appear here.
        self.calls: list[str] = []

    # --- tenancy plumbing every knowledge route depends on -----------------

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        return self._memberships.get((workspace_id, user_id))

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        agent = self._agents.get(agent_id)
        if agent is None or agent.workspace_id != workspace_id:
            return None
        return agent

    # --- helpers -------------------------------------------------------

    def _get(self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID) -> _SourceState | None:
        state = self._sources.get(source_id)
        if state is None or state.workspace_id != workspace_id or state.agent_id != agent_id:
            return None
        return state

    def _audit(self, *, action: str, resource_type: str, resource_id: uuid.UUID, actor_user_id: uuid.UUID) -> None:
        self.audit_events.append(
            {
                "action": action,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "actor_user_id": actor_user_id,
            }
        )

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
        )

    # --- source CRUD (c2 surface 1) -------------------------------------

    async def create_source(
        self, workspace_id, agent_id, *, source_type, title, content, qa, actor_user_id, reason, request_id
    ) -> KnowledgeSourceRow:
        source_id = uuid.uuid4()
        content_sha256 = f"sha-{hash(content)}"
        version = SourceVersionRow(
            id=uuid.uuid4(), source_id=source_id, version=1, content_sha256=content_sha256,
            content=content, qa=qa, status="staged", created_by=actor_user_id, created_at=_now(),
        )
        state = _SourceState(
            id=source_id, workspace_id=workspace_id, agent_id=agent_id,
            source_type=source_type, title=title, versions=[version],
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

    async def list_sources(self, workspace_id, agent_id, *, limit=None, offset=None) -> list[KnowledgeSourceRow]:
        rows = [
            self._row(s)
            for s in self._sources.values()
            if s.workspace_id == workspace_id and s.agent_id == agent_id
        ]
        rows.sort(key=lambda r: (r.created_at, r.id))
        if limit is None and offset is None:
            return rows
        start = offset or 0
        return rows[start : start + limit] if limit is not None else rows[start:]

    async def count_sources(self, workspace_id, agent_id) -> int:
        return len(
            [s for s in self._sources.values() if s.workspace_id == workspace_id and s.agent_id == agent_id]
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
        self, job_id, *, error, failure_kind, actor_user_id, request_id, lease_owner
    ) -> bool:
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
                distance = _cosine_distance(embedding, chunk.embedding)
                candidates.append(
                    RetrievedChunkRow(
                        chunk_id=chunk.id, source_id=chunk.source_id, source_version_id=chunk.source_version_id,
                        ordinal=chunk.ordinal, text=chunk.text, distance=distance,
                    )
                )
        candidates.sort(key=lambda c: c.distance)
        return candidates[:limit]


def _cosine_distance(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a)) or 1.0
    norm_b = math.sqrt(sum(y * y for y in b)) or 1.0
    return 1.0 - dot / (norm_a * norm_b)
