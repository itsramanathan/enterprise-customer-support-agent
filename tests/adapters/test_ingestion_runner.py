"""RED-first tests for `adapters/knowledge/ingestion_runner.py`'s
`InlineIngestionRunner` (`docs/specs/phase2-contracts.md` §2, TASK-0004
c1-5) — offline, against a fake repository/embedding-provider/chunker.
Real-Postgres activation semantics (§2's compare-and-set, concurrent
train||train, train||disable) are proven separately in
`tests/api/test_ingestion_activation.py` (c1-6, `@pytest.mark.infra`);
this file exercises the RUNNER's own control flow — the hash
short-circuit, the failure-injection seam, the "any exception ->
mark_job_failed with a user-visible message" rule — against fakes that
can be scripted to fail deterministically, which real Postgres cannot be
made to do on demand.
"""
from __future__ import annotations

import ast
import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from enterprise_support_agent.adapters.knowledge.errors import (
    USER_MESSAGES,
    ContentUnprocessableError,
    EmbeddingProviderError,
    IngestionFailureKind,
)
from enterprise_support_agent.adapters.knowledge.ingestion_runner import (
    InlineIngestionRunner,
)
from enterprise_support_agent.domain.knowledge import ChunkingOptions

# Never allowed in a persisted job error, regardless of failure class —
# the class of bug this task closes (raw internal text crossing the
# service boundary).
_FORBIDDEN_SUBSTRINGS = ("KNOWLEDGE_", "Traceback", "postgresql://")

WORKSPACE_ID = uuid.uuid4()
AGENT_ID = uuid.uuid4()
ACTOR_ID = uuid.uuid4()
SOURCE_ID = uuid.uuid4()


@dataclass
class _FakeJob:
    id: uuid.UUID
    source_id: uuid.UUID
    source_version_id: uuid.UUID
    status: str = "queued"
    error: str | None = None
    started_at: object = None
    finished_at: object = None
    created_at: object = None
    inject_failure: bool = False
    # TASK-0010 group (b): the pipeline now reads the actor/correlation id
    # off the JOB ROW (durable), not the runner's own constructor args —
    # defaults mirror `_runner()`'s constructor args below so every
    # existing test's expected message text ("Support code: req-1") is
    # unchanged.
    kind: str = "train"
    requested_by: uuid.UUID = ACTOR_ID
    request_id: str = "req-1"


@dataclass
class _FakeClaimedJob:
    job: _FakeJob
    workspace_id: object = None
    agent_id: object = None


@dataclass
class _FakeVersionSummary:
    id: uuid.UUID
    version: int
    content_sha256: str
    status: str = "active"
    created_at: object = None


@dataclass
class _FakeSource:
    id: uuid.UUID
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
    source_id: uuid.UUID
    content_sha256: str
    content: str
    qa: object = None


@dataclass
class _FakeRepository:
    job: _FakeJob
    source: _FakeSource
    version: _FakeVersion
    activate_result: bool = True
    staged_chunks: list = field(default_factory=list)
    copy_calls: list = field(default_factory=list)
    failed_calls: list = field(default_factory=list)
    activate_calls: list = field(default_factory=list)
    marked_running: bool = False
    claim_lease_owner: str | None = None

    async def get_job(self, workspace_id: object, agent_id: object, job_id: object) -> _FakeJob:
        return self.job

    async def get_source(self, workspace_id: object, agent_id: object, source_id: object) -> _FakeSource:
        return self.source

    async def get_source_version(
        self, workspace_id: object, agent_id: object, source_id: object, version_id: object
    ) -> _FakeVersion:
        return self.version

    async def claim_job(
        self, job_id: object, *, lease_owner: str, lease_seconds: int, queue: str = "default"
    ) -> _FakeClaimedJob | None:
        self.marked_running = True
        self.claim_lease_owner = lease_owner
        self.job.status = "running"
        return _FakeClaimedJob(job=self.job)

    async def mark_job_failed(
        self,
        job_id: object,
        *,
        error: str,
        failure_kind: str,
        actor_user_id: object,
        request_id: str,
        lease_owner: str,
    ) -> bool:
        self.failed_calls.append(error)
        self.job.status = "failed"
        self.job.error = error
        return True

    async def stage_chunks(
        self, source_version_id: object, chunks: list, *, workspace_id: object, agent_id: object, source_id: object
    ) -> None:
        self.staged_chunks.extend(chunks)

    async def copy_chunks(
        self,
        workspace_id: object,
        agent_id: object,
        source_id: object,
        *,
        from_version_id: object,
        to_version_id: object,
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
        if self.activate_result:
            self.job.status = "succeeded"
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


def _runner(repo: _FakeRepository, embedder: _FakeEmbeddingProvider, *, fail_injected: bool = False) -> InlineIngestionRunner:
    return InlineIngestionRunner(
        repository=repo,  # type: ignore[arg-type]
        embedding_provider=embedder,  # type: ignore[arg-type]
        chunker=_FakeChunker(),
        chunk_options=ChunkingOptions(strategy_name="fixed_window", window_size=800, overlap=100),
        workspace_id=WORKSPACE_ID,
        agent_id=AGENT_ID,
        actor_user_id=ACTOR_ID,
        request_id="req-1",
        lease_seconds=60,
        fail_injected=fail_injected, queue="default",
    )


def _fresh_repo(*, active: bool = False) -> _FakeRepository:
    version_id = uuid.uuid4()
    job = _FakeJob(id=uuid.uuid4(), source_id=SOURCE_ID, source_version_id=version_id)
    version = _FakeVersion(id=version_id, source_id=SOURCE_ID, content_sha256="sha-new", content="hello world")
    source = _FakeSource(
        id=SOURCE_ID,
        active_version_id=uuid.uuid4() if active else None,
        active_version=_FakeVersionSummary(id=uuid.uuid4(), version=1, content_sha256="sha-old") if active else None,
    )
    return _FakeRepository(job=job, source=source, version=version)


def test_successful_run_marks_job_running_stages_chunks_and_activates() -> None:
    repo = _fresh_repo()
    embedder = _FakeEmbeddingProvider()
    runner = _runner(repo, embedder)

    asyncio.run(runner.run(repo.job.id))

    assert repo.marked_running is True
    assert len(repo.staged_chunks) == 1
    assert len(repo.activate_calls) == 1
    assert repo.job.status == "succeeded"
    assert not repo.failed_calls


def test_hash_short_circuit_skips_embed_but_copies_chunks_from_the_active_version() -> None:
    """c1 review defect: the short-circuit must copy the active
    version's chunk rows to the new version, never leave it chunkless —
    ADR 0003 rule 2 is "skip re-embedding", not "serve nothing"."""
    repo = _fresh_repo(active=True)
    repo.version.content_sha256 = repo.source.active_version.content_sha256  # type: ignore[union-attr]
    embedder = _FakeEmbeddingProvider()
    runner = _runner(repo, embedder)

    asyncio.run(runner.run(repo.job.id))

    assert embedder.embed_calls == []
    assert repo.staged_chunks == []
    assert repo.copy_calls == [(repo.source.active_version_id, repo.version.id)]
    assert len(repo.activate_calls) == 1
    assert repo.job.status == "succeeded"


def test_activation_lost_marks_job_failed_with_activation_lost_message() -> None:
    repo = _fresh_repo()
    repo.activate_result = False
    runner = _runner(repo, _FakeEmbeddingProvider())

    asyncio.run(runner.run(repo.job.id))

    assert repo.failed_calls == [
        f"{USER_MESSAGES[IngestionFailureKind.ACTIVATION_LOST]} Support code: req-1"
    ]
    assert repo.job.status == "failed"


def test_embedding_provider_failure_marks_job_failed_with_user_visible_message() -> None:
    repo = _fresh_repo()

    class _RaisingEmbedder:
        dimensions = 4

        async def embed(self, texts: list[str]) -> list[list[float]]:
            raise EmbeddingProviderError("embedding backend unreachable: connection refused")

    runner = _runner(repo, _RaisingEmbedder())  # type: ignore[arg-type]

    asyncio.run(runner.run(repo.job.id))

    assert repo.failed_calls == [
        f"{USER_MESSAGES[IngestionFailureKind.PROVIDER_UNAVAILABLE]} Support code: req-1"
    ]
    assert repo.job.status == "failed"
    assert not repo.activate_calls


def test_failure_injected_flag_fails_the_job_without_touching_activation() -> None:
    repo = _fresh_repo()
    runner = _runner(repo, _FakeEmbeddingProvider(), fail_injected=True)

    asyncio.run(runner.run(repo.job.id))

    assert repo.failed_calls == [
        f"{USER_MESSAGES[IngestionFailureKind.INJECTED_FAILURE]} Support code: req-1"
    ]
    assert repo.job.status == "failed"
    assert not repo.activate_calls
    assert not repo.staged_chunks


def test_unprocessable_content_marks_job_failed_with_content_unprocessable_message() -> None:
    repo = _fresh_repo()

    class _RaisingChunker:
        def chunk(self, text: str, options: ChunkingOptions) -> list[str]:
            raise ContentUnprocessableError("could not parse content: unsupported encoding")

    runner = InlineIngestionRunner(
        repository=repo,  # type: ignore[arg-type]
        embedding_provider=_FakeEmbeddingProvider(),  # type: ignore[arg-type]
        chunker=_RaisingChunker(),
        chunk_options=ChunkingOptions(strategy_name="fixed_window", window_size=800, overlap=100),
        workspace_id=WORKSPACE_ID,
        agent_id=AGENT_ID,
        actor_user_id=ACTOR_ID,
        request_id="req-1",
        lease_seconds=60, queue="default",
    )

    asyncio.run(runner.run(repo.job.id))

    assert repo.failed_calls == [
        f"{USER_MESSAGES[IngestionFailureKind.CONTENT_UNPROCESSABLE]} Support code: req-1"
    ]
    assert repo.job.status == "failed"
    assert not repo.activate_calls


def test_unknown_exception_marks_job_failed_with_the_generic_internal_message() -> None:
    repo = _fresh_repo()

    class _RaisingEmbedder:
        dimensions = 4

        async def embed(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError()

    runner = _runner(repo, _RaisingEmbedder())  # type: ignore[arg-type]

    asyncio.run(runner.run(repo.job.id))

    assert repo.failed_calls == [
        f"{USER_MESSAGES[IngestionFailureKind.INTERNAL]} Support code: req-1"
    ]


@pytest.mark.parametrize(
    ("failure_kind", "exc_factory"),
    [
        ("injected_failure", None),  # constructed via fail_injected=True below
        ("provider_unavailable", lambda: EmbeddingProviderError("dsn=postgresql://user:pw@host/db")),
        ("content_unprocessable", lambda: ContentUnprocessableError("Traceback (most recent call last)")),
        ("activation_lost", None),  # no exception; the CAS-lost branch
        ("unknown_exception", lambda: KeyError("KNOWLEDGE_INGESTION_FAILURE_INJECTION=true")),
    ],
)
def test_failed_job_error_is_a_translated_message_with_support_code_never_raw_exception_text(
    failure_kind: str, exc_factory: object
) -> None:
    repo = _fresh_repo()
    fail_injected = failure_kind == "injected_failure"

    if failure_kind == "activation_lost":
        repo.activate_result = False
        runner = _runner(repo, _FakeEmbeddingProvider())
    elif failure_kind in ("provider_unavailable", "unknown_exception"):
        exc = exc_factory()  # type: ignore[operator]

        class _RaisingEmbedder:
            dimensions = 4

            async def embed(self, texts: list[str]) -> list[list[float]]:
                raise exc

        runner = _runner(repo, _RaisingEmbedder())  # type: ignore[arg-type]
    elif failure_kind == "content_unprocessable":
        exc = exc_factory()  # type: ignore[operator]

        class _RaisingChunker:
            def chunk(self, text: str, options: ChunkingOptions) -> list[str]:
                raise exc

        runner = InlineIngestionRunner(
            repository=repo,  # type: ignore[arg-type]
            embedding_provider=_FakeEmbeddingProvider(),  # type: ignore[arg-type]
            chunker=_RaisingChunker(),
            chunk_options=ChunkingOptions(strategy_name="fixed_window", window_size=800, overlap=100),
            workspace_id=WORKSPACE_ID,
            agent_id=AGENT_ID,
            actor_user_id=ACTOR_ID,
            request_id="req-1",
            lease_seconds=60, queue="default",
        )
    else:
        runner = _runner(repo, _FakeEmbeddingProvider(), fail_injected=fail_injected)

    asyncio.run(runner.run(repo.job.id))

    assert repo.job.status == "failed"
    [error] = repo.failed_calls

    # (a) matches one of a closed set of sentences
    assert error in {f"{sentence} Support code: req-1" for sentence in USER_MESSAGES.values()}
    # (b) ends with "Support code: <request_id>"
    assert error.endswith("Support code: req-1")
    # (c) contains none of: the exception's str, its class name, and the
    # other forbidden substrings — the injected-failure/activation-lost
    # cases have no exception instance to check against.
    if failure_kind not in ("injected_failure", "activation_lost"):
        assert str(exc) not in error  # type: ignore[possibly-undefined]
        assert type(exc).__name__ not in error  # type: ignore[possibly-undefined]
    for forbidden in _FORBIDDEN_SUBSTRINGS:
        assert forbidden not in error


def test_ingestion_failure_is_logged_with_the_request_id(caplog: pytest.LogCaptureFixture) -> None:
    repo = _fresh_repo()
    runner = _runner(repo, _FakeEmbeddingProvider(), fail_injected=True)

    with caplog.at_level(logging.ERROR, logger="enterprise_support_agent.adapters.knowledge"):
        asyncio.run(runner.run(repo.job.id))

    matching = [r for r in caplog.records if getattr(r, "request_id", None) == "req-1"]
    assert matching, "expected a log record carrying request_id=req-1"
    assert matching[0].exc_info is not None  # logger.exception, not logger.error


def test_inline_runner_claims_by_id_with_inline_prefixed_lease_owner() -> None:
    """TASK-0010 group (b), contracts §11.2 step 1: "the inline host
    claims by id with the same guarded shape (`lease_owner =
    'inline:<request_id>'`)"."""
    repo = _fresh_repo()
    runner = _runner(repo, _FakeEmbeddingProvider())

    asyncio.run(runner.run(repo.job.id))

    assert repo.claim_lease_owner == "inline:req-1"


_RUNNER_PATH = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_support_agent"
    / "adapters"
    / "knowledge"
    / "ingestion_runner.py"
)
# TASK-0010 group (b): the pipeline stages now live in
# `ingestion_pipeline.py` ONLY — this module must be a thin host
# (`claim_job` + `get_job` and nothing else touching a stage or the
# activation write).
_FORBIDDEN_STAGE_CALL_NAMES = {"stage_chunks", "copy_chunks", "activate_version", "embed", "chunk"}


def test_runner_module_hosts_no_stage_logic_directly() -> None:
    """Static, structural-only (same discipline as
    `tests/invariants/test_job_errors_are_translated.py`): an AST walk
    over `ingestion_runner.py` asserting it contains no direct call to
    any pipeline-stage method. `run_claimed_job(...)` itself IS an
    allowed call (that's the delegation this module exists to make)."""
    tree = ast.parse(_RUNNER_PATH.read_text(), filename=str(_RUNNER_PATH))
    violations: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _FORBIDDEN_STAGE_CALL_NAMES
        ):
            violations.append(f"{_RUNNER_PATH.name}:{node.lineno}: .{node.func.attr}(...)")
    assert not violations, (
        "ingestion_runner.py must host no stage logic directly — every stage call belongs in "
        f"ingestion_pipeline.py; violations: {violations}"
    )
