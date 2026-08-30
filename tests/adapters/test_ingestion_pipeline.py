"""RED-first tests for `adapters/knowledge/ingestion_pipeline.py`'s
`run_claimed_job` (TASK-0010 group (b), `docs/specs/phase2-contracts.md`
§11.2 step 3, ADR 0038) — the ONE stage implementation both the inline
host (`ingestion_runner.py`) and the worker
(`knowledge/ingestion_worker.py`) call. Offline, against fake
repository/embedding-provider/chunker doubles built directly from the
real `ClaimedJob`/`IngestionJobRow` dataclasses (both plain, already
importable from `api.repository`) rather than a second set of
hand-rolled fakes — this module takes an already-claimed job, so there
is no `claim_job`/`get_job` surface to fake here (that lives in
`test_ingestion_runner.py`).

Behavioural overlap with `test_ingestion_runner.py` is intentional: the
inline runner is now a thin host of this module, so its own tests
already exercise this code path end-to-end. This file additionally
proves the two things only reachable by calling `run_claimed_job`
directly: the `lease_owner` argument reaches every failure/activation
write, and the two TASK-0010 branches (`kind != 'train'`,
`requested_by IS NULL`) that have no equivalent in slice 1's
runner-only surface.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field

from enterprise_support_agent.adapters.knowledge.errors import (
    USER_MESSAGES,
    EmbeddingProviderError,
    IngestionFailureKind,
)
from enterprise_support_agent.adapters.knowledge.ingestion_pipeline import run_claimed_job
from enterprise_support_agent.api.repository import ClaimedJob, IngestionJobRow
from enterprise_support_agent.domain.knowledge import ChunkingOptions

WORKSPACE_ID = uuid.uuid4()
AGENT_ID = uuid.uuid4()
ACTOR_ID = uuid.uuid4()
SOURCE_ID = uuid.uuid4()


@dataclass
class _FakeVersionSummary:
    id: uuid.UUID
    content_sha256: str


@dataclass
class _FakeSource:
    active_version_id: uuid.UUID | None
    active_version: _FakeVersionSummary | None = None
    # TASK-0012 (§13.1): `run_claimed_job` now branches on
    # `source.source_type` for the file-source pre-stage — every
    # construction site in this file is a `text|qa`-shaped fixture, so
    # `"text"` (never `"file"`) keeps every existing test's pipeline path
    # unchanged.
    source_type: str = "text"


@dataclass
class _FakeVersion:
    id: uuid.UUID
    content_sha256: str
    content: str


@dataclass
class _FakeRepo:
    source: _FakeSource
    version: _FakeVersion
    activate_result: bool = True
    staged_chunks: list = field(default_factory=list)
    copy_calls: list = field(default_factory=list)
    failed_calls: list = field(default_factory=list)
    activate_calls: list = field(default_factory=list)

    async def get_source(self, workspace_id: object, agent_id: object, source_id: object) -> _FakeSource:
        return self.source

    async def get_source_version(
        self, workspace_id: object, agent_id: object, source_id: object, version_id: object
    ) -> _FakeVersion:
        return self.version

    async def mark_job_failed(
        self, job_id: object, *, error: str, failure_kind: str, actor_user_id: object, request_id: str, lease_owner: str
    ) -> bool:
        self.failed_calls.append((error, failure_kind, actor_user_id, request_id, lease_owner))
        return True

    async def stage_chunks(
        self, source_version_id: object, chunks: list, *, workspace_id: object, agent_id: object, source_id: object
    ) -> None:
        self.staged_chunks.extend(chunks)

    async def copy_chunks(
        self, workspace_id: object, agent_id: object, source_id: object, *, from_version_id: object, to_version_id: object
    ) -> None:
        self.copy_calls.append((from_version_id, to_version_id))

    async def activate_version(
        self,
        workspace_id: object,
        source_id: object,
        version_id: object,
        *,
        expected_previous: object,
        actor_user_id: object,
        request_id: str,
        job_id: object,
        lease_owner: str,
    ) -> bool:
        self.activate_calls.append((source_id, version_id, expected_previous))
        return self.activate_result


class _FakeEmbeddingProvider:
    dimensions = 4

    def __init__(self) -> None:
        self.embed_calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls.append(texts)
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]


class _FakeChunker:
    def chunk(self, text: str, options: ChunkingOptions) -> list[str]:
        return [text] if text else []


def _job_row(**overrides: object) -> IngestionJobRow:
    defaults: dict[str, object] = dict(
        id=uuid.uuid4(),
        source_id=SOURCE_ID,
        source_version_id=uuid.uuid4(),
        status="running",
        error=None,
        started_at=None,
        finished_at=None,
        created_at=None,
        max_attempts=3,
        queue="default",
        kind="train",
        requested_by=ACTOR_ID,
        request_id="req-1",
        inject_failure=False,
    )
    defaults.update(overrides)
    return IngestionJobRow(**defaults)  # type: ignore[arg-type]


def _claimed(job: IngestionJobRow) -> ClaimedJob:
    return ClaimedJob(job=job, workspace_id=WORKSPACE_ID, agent_id=AGENT_ID)


def _options() -> ChunkingOptions:
    return ChunkingOptions(strategy_name="fixed_window", window_size=800, overlap=100)


def test_success_path_stages_chunks_and_activates_with_lease_owner() -> None:
    version_id = uuid.uuid4()
    job = _job_row(source_version_id=version_id)
    repo = _FakeRepo(
        source=_FakeSource(active_version_id=None),
        version=_FakeVersion(id=version_id, content_sha256="sha-new", content="hello"),
    )
    embedder = _FakeEmbeddingProvider()

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=embedder,
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-1",
        )
    )

    assert len(repo.staged_chunks) == 1
    assert repo.activate_calls == [(SOURCE_ID, version_id, None)]
    assert not repo.failed_calls


def test_hash_short_circuit_copies_chunks_instead_of_embedding() -> None:
    version_id = uuid.uuid4()
    active_id = uuid.uuid4()
    job = _job_row(source_version_id=version_id)
    repo = _FakeRepo(
        source=_FakeSource(
            active_version_id=active_id,
            active_version=_FakeVersionSummary(id=active_id, content_sha256="sha-same"),
        ),
        version=_FakeVersion(id=version_id, content_sha256="sha-same", content="hello"),
    )
    embedder = _FakeEmbeddingProvider()

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=embedder,
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-1",
        )
    )

    assert embedder.embed_calls == []
    assert repo.copy_calls == [(active_id, version_id)]
    assert not repo.failed_calls


def test_provider_failure_calls_mark_job_failed_with_lease_owner_and_translated_error() -> None:
    version_id = uuid.uuid4()
    job = _job_row(source_version_id=version_id)
    repo = _FakeRepo(
        source=_FakeSource(active_version_id=None),
        version=_FakeVersion(id=version_id, content_sha256="sha", content="hi"),
    )

    class _Raising:
        dimensions = 4

        async def embed(self, texts: list[str]) -> list[list[float]]:
            raise EmbeddingProviderError("boom")

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=_Raising(),  # type: ignore[arg-type]
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-9",
        )
    )

    [(error, failure_kind, actor, request_id, lease_owner)] = repo.failed_calls
    assert failure_kind == IngestionFailureKind.PROVIDER_UNAVAILABLE
    assert actor == ACTOR_ID
    assert request_id == "req-1"
    assert lease_owner == "worker-9"
    assert error == f"{USER_MESSAGES[IngestionFailureKind.PROVIDER_UNAVAILABLE]} Support code: req-1"


def test_inject_failure_flag_on_the_row_fails_with_injected_failure_kind() -> None:
    version_id = uuid.uuid4()
    job = _job_row(source_version_id=version_id, inject_failure=True)
    repo = _FakeRepo(
        source=_FakeSource(active_version_id=None),
        version=_FakeVersion(id=version_id, content_sha256="sha", content="hi"),
    )

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=_FakeEmbeddingProvider(),
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-1",
        )
    )

    [(error, failure_kind, *_rest)] = repo.failed_calls
    assert failure_kind == IngestionFailureKind.INJECTED_FAILURE
    assert not repo.activate_calls
    assert not repo.staged_chunks


def test_unsupported_job_kind_fails_immediately_without_touching_the_source() -> None:
    """CHANGED BY TASK-0015.3, for the same reason and in the same way as
    `tests/api/test_ingestion_worker.py`'s sibling test: `source_sync` is
    now a SUPPORTED, claimable kind (contracts §15.6) and can no longer
    stand in for a kind this deployment does not execute. `agent_sync`
    replaces it — §15.6 makes it "the name of a request, not of a job" and
    deliberately keeps it out of `SUPPORTED_JOB_KINDS`, while migration
    0010's `ingestion_jobs_kind_check` still admits the value, so such a
    row remains writable and must fail closed. Every assertion below is
    the original one, unweakened."""
    job = _job_row(kind="agent_sync", source_version_id=None)
    repo = _FakeRepo(
        source=_FakeSource(active_version_id=None),
        version=_FakeVersion(id=uuid.uuid4(), content_sha256="x", content="x"),
    )

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=_FakeEmbeddingProvider(),
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-1",
        )
    )

    [(error, failure_kind, *_rest)] = repo.failed_calls
    assert failure_kind == IngestionFailureKind.UNSUPPORTED_JOB_KIND
    assert error == f"{USER_MESSAGES[IngestionFailureKind.UNSUPPORTED_JOB_KIND]} Support code: req-1"
    assert not repo.activate_calls
    assert not repo.staged_chunks


def test_activation_lost_marks_job_failed_with_activation_lost_kind() -> None:
    version_id = uuid.uuid4()
    job = _job_row(source_version_id=version_id)
    repo = _FakeRepo(
        source=_FakeSource(active_version_id=None),
        version=_FakeVersion(id=version_id, content_sha256="sha", content="hi"),
        activate_result=False,
    )

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=_FakeEmbeddingProvider(),
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-1",
        )
    )

    [(error, failure_kind, *_rest)] = repo.failed_calls
    assert failure_kind == IngestionFailureKind.ACTIVATION_LOST
    assert error == f"{USER_MESSAGES[IngestionFailureKind.ACTIVATION_LOST]} Support code: req-1"


def test_null_actor_row_is_refused_without_any_repository_write() -> None:
    """TASK-0010 group (b) decision: `mark_job_failed` requires a real
    `actor_user_id` (not Optional) for its audit write, so a row with no
    `requested_by` cannot be failed through the audited path at all. This
    is not only a pre-0008 backfill concern — `enqueue_due_source_syncs`
    (repository.py) inserts `source_sync` rows with no `requested_by`
    either, so this branch is live from day one for that kind. The
    pipeline refuses to run such a row and writes nothing; the lease is
    left to expire, and `claim_next_job`'s own attempts-exhaustion branch
    (`_finalize_claim`) fails the row with `lease_expired` with no audit
    write required — the only path this pipeline has for an actor-less
    job. See `ingestion_pipeline.py`'s module docstring for the same
    note."""
    job = _job_row(requested_by=None)
    repo = _FakeRepo(
        source=_FakeSource(active_version_id=None),
        version=_FakeVersion(id=job.source_version_id, content_sha256="s", content="c"),  # type: ignore[arg-type]
    )

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=_FakeEmbeddingProvider(),
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-1",
        )
    )

    assert not repo.failed_calls
    assert not repo.activate_calls
    assert not repo.staged_chunks
    assert not repo.copy_calls


def test_null_actor_row_with_non_train_kind_is_also_refused() -> None:
    job = _job_row(requested_by=None, kind="source_sync", source_version_id=None)
    repo = _FakeRepo(
        source=_FakeSource(active_version_id=None),
        version=_FakeVersion(id=uuid.uuid4(), content_sha256="s", content="c"),
    )

    asyncio.run(
        run_claimed_job(
            _claimed(job),
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=_FakeEmbeddingProvider(),
            chunker=_FakeChunker(),
            chunk_options=_options(),
            lease_owner="worker-1",
        )
    )

    assert not repo.failed_calls
