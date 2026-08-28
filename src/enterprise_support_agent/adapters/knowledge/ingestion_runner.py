"""`InlineIngestionRunner` — the slice-1 `KnowledgeIngestion` adapter
(ADR 0037 §2.4, `docs/specs/phase2-contracts.md` §2): "executes
synchronously inside the request after the job row is committed as
`queued`". Constructed per-request with its tenancy/actor context bound
(`workspace_id`, `agent_id`, `actor_user_id`, `request_id`) — the
`KnowledgeIngestion.run(job_id)` Protocol shape takes only `job_id`, so
those must be captured at construction rather than passed to `run`.

Pipeline, in order (§2): mark running -> load the job's OWN source
version (already sanitized at write, §1) -> hash short-circuit (ADR 0003
rule 2: identical `content_sha256` as the currently-active version skips
straight to activation) -> chunk -> embed -> stage chunks -> activate.
Any exception anywhere in that span is caught ONCE, at the top, and
converted to `mark_job_failed` with a user-visible message (never a
traceback, §2) — the active pointer is untouched because nothing in this
runner ever writes it except `activate_version`'s own CAS.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Protocol

from enterprise_support_agent.adapters.knowledge.errors import (
    IngestionFailureInjected,
    IngestionFailureKind,
    classify,
    translate,
)
from enterprise_support_agent.api.repository import (
    ClaimedJob,
    IngestionJobRow,
    KnowledgeSourceRow,
    SourceVersionRow,
)
from enterprise_support_agent.domain.knowledge import ChunkingOptions, IngestionJob
from enterprise_support_agent.ports.knowledge_ingestion import ChunkingStrategy, EmbeddingProvider

__all__ = ["IngestionFailureInjected", "InlineIngestionRunner"]

logger = logging.getLogger("enterprise_support_agent.adapters.knowledge")


class _RepositoryForIngestion(Protocol):
    """The exact subset of `api.repository.WorkspaceAgentRepository` this
    runner depends on, declared narrowly here (rather than importing the
    full Protocol) so the dependency surface is self-evident and a test
    double only needs to implement what's actually called. Return types
    are the real Row dataclasses from `api.repository` — safe to import
    (that module never imports this one, no circular dependency) and it
    replaces every `# type: ignore[attr-defined]` this file used to carry
    with a real mypy-checked attribute access."""

    async def get_job(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, job_id: uuid.UUID
    ) -> IngestionJobRow | None: ...

    async def get_source(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> KnowledgeSourceRow | None: ...

    async def get_source_version(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID, version_id: uuid.UUID
    ) -> SourceVersionRow | None: ...

    async def claim_job(self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int) -> ClaimedJob | None: ...

    async def mark_job_failed(
        self,
        job_id: uuid.UUID,
        *,
        error: str,
        failure_kind: str,
        actor_user_id: uuid.UUID,
        request_id: str,
        lease_owner: str,
    ) -> bool: ...

    async def stage_chunks(
        self,
        source_version_id: uuid.UUID,
        chunks: list[tuple[int, str, list[float]]],
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> None: ...

    async def copy_chunks(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        from_version_id: uuid.UUID,
        to_version_id: uuid.UUID,
    ) -> None: ...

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


@dataclass
class InlineIngestionRunner:
    repository: _RepositoryForIngestion
    embedding_provider: EmbeddingProvider
    chunker: ChunkingStrategy
    chunk_options: ChunkingOptions
    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    actor_user_id: uuid.UUID
    request_id: str
    # TASK-0010 (contracts §11.3). Required, no default — "no literals for
    # limits" (review fix): every caller must supply
    # `Settings.knowledge_job_lease_seconds` explicitly rather than
    # silently falling back to a baked-in literal. Declared before
    # `fail_injected` (which stays defaulted — it is a test/dev seam, not
    # a limit) so the dataclass's own field-ordering rule enforces this.
    lease_seconds: int
    fail_injected: bool = False

    async def run(self, job_id: uuid.UUID) -> IngestionJob:
        # TASK-0010 (§11.2): "the inline host claims by id ... lease_owner
        # = 'inline:<request_id>'" — computed once, up front, so the
        # except clause below can guard its own mark_job_failed call with
        # it regardless of where in the pipeline a failure occurred.
        lease_owner = f"inline:{self.request_id}"
        try:
            job_row = await self.repository.get_job(self.workspace_id, self.agent_id, job_id)
            if job_row is None:
                raise ValueError(f"no such ingestion job {job_id}")
            source_id = job_row.source_id
            source_version_id = job_row.source_version_id
            if source_version_id is None:
                raise ValueError(f"ingestion job {job_id} has no source_version_id (kind={job_row.kind!r})")

            source = await self.repository.get_source(self.workspace_id, self.agent_id, source_id)
            if source is None:
                raise ValueError(f"no such source {source_id}")
            # Read BEFORE any mutation — this is exactly the CAS's
            # `expected_previous` (§2): the version that was active when
            # this run started, not whatever's active by the time
            # activate_version's own transaction runs.
            expected_previous = source.active_version_id
            active_summary = source.active_version

            claimed = await self.repository.claim_job(job_id, lease_owner=lease_owner, lease_seconds=self.lease_seconds)
            if claimed is None:
                raise ValueError(f"could not claim ingestion job {job_id} (already claimed, or terminal)")

            # §11.2 step 4 / §10: the persisted flag (arms via a job the
            # route enqueued with inject_failure=True) OR the constructor
            # flag (the pre-TASK-0010 seam some callers still use) — same
            # simulated failure either way.
            if self.fail_injected or claimed.job.inject_failure:
                raise IngestionFailureInjected("KNOWLEDGE_INGESTION_FAILURE_INJECTION=true")

            version = await self.repository.get_source_version(
                self.workspace_id, self.agent_id, source_id, source_version_id
            )
            if version is None:
                raise ValueError(f"no such source version {source_version_id}")

            # ADR 0003 rule 2 hash short-circuit: identical sanitized
            # content as the currently-active version skips straight to
            # activation without re-chunking/re-embedding.
            already_current = (
                active_summary is not None and version.content_sha256 == active_summary.content_sha256
            )
            if already_current:
                # ADR 0003 rule 2 is "skip re-embedding", never "serve
                # nothing": retrieval (§4) joins knowledge_chunks on the
                # ACTIVE version id, so the new version needs its own
                # chunk rows even when their content is byte-identical
                # to the version it's replacing — copied, not
                # re-embedded (c1 review defect fix).
                assert expected_previous is not None  # already_current implies active_summary is not None
                await self.repository.copy_chunks(
                    self.workspace_id,
                    self.agent_id,
                    source_id,
                    from_version_id=expected_previous,
                    to_version_id=source_version_id,
                )
            else:
                chunk_texts = self.chunker.chunk(version.content, self.chunk_options)
                if chunk_texts:
                    embeddings = await self.embedding_provider.embed(chunk_texts)
                    await self.repository.stage_chunks(
                        source_version_id,
                        [
                            (ordinal, text, embedding)
                            for ordinal, (text, embedding) in enumerate(zip(chunk_texts, embeddings))
                        ],
                        workspace_id=self.workspace_id,
                        agent_id=self.agent_id,
                        source_id=source_id,
                    )

            activated = await self.repository.activate_version(
                self.workspace_id,
                source_id,
                source_version_id,
                expected_previous=expected_previous,
                actor_user_id=self.actor_user_id,
                request_id=self.request_id,
                job_id=job_id,
                lease_owner=lease_owner,
            )
            if not activated:
                await self.repository.mark_job_failed(
                    job_id,
                    error=translate(IngestionFailureKind.ACTIVATION_LOST, self.request_id),
                    failure_kind=IngestionFailureKind.ACTIVATION_LOST,
                    actor_user_id=self.actor_user_id,
                    request_id=self.request_id,
                    lease_owner=lease_owner,
                )
        except Exception as exc:  # noqa: BLE001 - §2: every pipeline-stage failure marks the job failed
            # §8 / TASK-0008 (P2-037): the diagnostic (exc, class, traceback)
            # goes ONLY to the log, keyed by request id; the persisted job
            # error is always the closed translation table's text (never
            # str(exc)) — see adapters/knowledge/errors.py.
            logger.exception(
                "ingestion job %s failed (%s)",
                job_id,
                type(exc).__name__,
                extra={"request_id": self.request_id},
            )
            await self.repository.mark_job_failed(
                job_id,
                error=translate(exc, self.request_id),
                failure_kind=classify(exc),
                actor_user_id=self.actor_user_id,
                request_id=self.request_id,
                lease_owner=lease_owner,
            )

        final = await self.repository.get_job(self.workspace_id, self.agent_id, job_id)
        assert final is not None
        return IngestionJob(
            id=final.id,
            source_id=final.source_id,
            # IngestionJobRow.source_version_id is nullable as of TASK-0010
            # (sync-kind jobs have none at enqueue); domain.IngestionJob
            # still narrows it to `UUID` — this runner only ever executes
            # `kind='train'` jobs (checked above, before this point is
            # ever reached), which always carry one.
            source_version_id=final.source_version_id,  # type: ignore[arg-type]
            # IngestionJobRow.status is plain `str` at the repository
            # layer (the DB CHECK constraint enforces the enum, not
            # mypy — same shape as every other row dataclass in
            # repository.py); domain.IngestionJob narrows it to a
            # Literal, so this one assignment needs the ignore.
            status=final.status,  # type: ignore[arg-type]
            error=final.error,
            started_at=final.started_at,
            finished_at=final.finished_at,
            created_at=final.created_at,
        )
