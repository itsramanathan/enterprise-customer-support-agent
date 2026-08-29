"""`InlineIngestionRunner` — the dev/test fast-path `KnowledgeIngestion`
adapter (ADR 0038 §2.4: "the inline runner remains ... behind
`KNOWLEDGE_JOB_EXECUTION=inline`"). TASK-0010 group (b) extracted every
pipeline stage into `adapters/knowledge/ingestion_pipeline.py`'s
`run_claimed_job` — this module is now a THIN host: it claims the job by
id (`lease_owner='inline:<request_id>'`, contracts §11.2 step 1's inline
variant) and delegates everything else. A static test
(`tests/adapters/test_ingestion_runner.py::
test_runner_module_hosts_no_stage_logic_directly`) enforces that no
stage call (`stage_chunks`/`copy_chunks`/`activate_version`/`embed`/
`chunk`) is ever made directly from this file again.

`fail_injected` is the pre-TASK-0010 constructor seam some callers still
use (`routes/knowledge.py`'s `InlineIngestionRunner(...,
fail_injected=body.inject_failure)`); it is folded into the claimed job's
own `inject_failure` flag before handing off to the pipeline, so there is
exactly one raise site for the simulated failure regardless of which seam
armed it.
"""
from __future__ import annotations

import dataclasses
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureInjected
from enterprise_support_agent.adapters.knowledge.ingestion_pipeline import run_claimed_job
from enterprise_support_agent.api.repository import (
    BlobRow,
    ClaimedJob,
    IngestionJobRow,
    KnowledgeSourceRow,
    SourceVersionRow,
)
from enterprise_support_agent.domain.knowledge import AuditEventSpec, ChunkingOptions, IngestionJob
from enterprise_support_agent.ports.blob_store import BlobStore
from enterprise_support_agent.ports.knowledge_ingestion import ChunkingStrategy, EmbeddingProvider
from enterprise_support_agent.ports.malware_scanner import MalwareScanner

__all__ = ["IngestionFailureInjected", "InlineIngestionRunner"]


class _RepositoryForIngestion(Protocol):
    """The exact subset of `api.repository.WorkspaceAgentRepository` this
    runner (and, transitively, `run_claimed_job`) depends on — declared
    narrowly here, same discipline the pre-TASK-0010 version of this
    module already used. Return types are the real Row dataclasses from
    `api.repository` (no circular import, that module never imports this
    one)."""

    async def get_job(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, job_id: uuid.UUID
    ) -> IngestionJobRow | None: ...

    async def claim_job(
        self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int, queue: str
    ) -> ClaimedJob | None: ...

    # --- everything run_claimed_job needs from the same repository object ---

    async def get_source(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> KnowledgeSourceRow | None: ...

    async def get_source_version(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID, version_id: uuid.UUID
    ) -> SourceVersionRow | None: ...

    async def mark_job_failed(
        self,
        job_id: uuid.UUID,
        *,
        error: str,
        failure_kind: str,
        actor_user_id: uuid.UUID,
        request_id: str,
        lease_owner: str,
        extra_audit_events: list[AuditEventSpec] | None = None,
    ) -> bool: ...

    # TASK-0012 (§13.4): a file source's train job now runs through THIS
    # host too (the file-type 409 on train is withdrawn) — widened to
    # match `ingestion_pipeline._RepositoryForPipeline`'s own three new
    # methods exactly (see that Protocol's docstring for why they are
    # declared directly there rather than cast at the call site).
    async def get_blob(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, blob_id: uuid.UUID
    ) -> BlobRow | None: ...

    async def record_scan_result(
        self,
        version_id: uuid.UUID,
        *,
        scan_status: str,
        scan_engine: str,
        scan_signature_version: str | None,
        scanned_at: datetime,
        job_id: uuid.UUID,
        lease_owner: str,
    ) -> bool: ...

    async def record_parse_result(
        self,
        version_id: uuid.UUID,
        *,
        content: str,
        content_sha256: str,
        job_id: uuid.UUID,
        lease_owner: str,
        now: datetime,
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
    # No default — "no literals for limits" (review fix): every caller
    # must supply `Settings.knowledge_job_lease_seconds` explicitly.
    lease_seconds: int
    # TASK-0010 group (b2) review fix: REQUIRED, no default — same "no
    # literal defaults" discipline as `lease_seconds` above. A runner
    # that silently claimed from a baked-in "default" queue while
    # `Settings.knowledge_job_queue` said otherwise would be exactly the
    # config-drift class this rule exists to close: `queue` decides
    # which queue is actually claimed from, not a cosmetic label. Every
    # caller — `routes/knowledge.py` (real production) and every test
    # construction site — supplies it explicitly.
    queue: str
    fail_injected: bool = False
    # TASK-0012 (§13.4): threaded through to `run_claimed_job`'s own
    # file-source dependencies. Defaulted `None` — a caller that never
    # trains a file source through this host keeps compiling and working
    # unchanged (every real file-source claim without these fails closed
    # inside `run_claimed_job`, never silently). `routes/knowledge.py`
    # (the one production caller) always supplies all of them, built from
    # the same `Settings` the request already resolved.
    blob_store: BlobStore | None = None
    malware_scanner: MalwareScanner | None = None
    parse_timeout_s: int | None = None
    parse_memory_mb: int | None = None
    parse_max_chars: int | None = None
    parse_max_pages: int | None = None
    parse_max_decompressed_bytes: int | None = None
    parse_memory_enforcement: str | None = None

    async def run(self, job_id: uuid.UUID) -> IngestionJob:
        # §11.2 step 1: "the inline host claims by id ... lease_owner =
        # 'inline:<request_id>'" — computed once, up front.
        lease_owner = f"inline:{self.request_id}"
        claimed = await self.repository.claim_job(
            job_id, lease_owner=lease_owner, lease_seconds=self.lease_seconds, queue=self.queue
        )
        if claimed is not None:
            if self.fail_injected and not claimed.job.inject_failure:
                # Fold the pre-TASK-0010 constructor seam into the row's
                # own persisted flag, so the pipeline has exactly one
                # thing to check (`row.inject_failure`) regardless of
                # which seam armed it.
                claimed = dataclasses.replace(
                    claimed, job=dataclasses.replace(claimed.job, inject_failure=True)
                )
            await run_claimed_job(
                claimed,
                repository=self.repository,
                embedding_provider=self.embedding_provider,
                chunker=self.chunker,
                chunk_options=self.chunk_options,
                lease_owner=lease_owner,
                blob_store=self.blob_store,
                malware_scanner=self.malware_scanner,
                parse_timeout_s=self.parse_timeout_s,
                parse_memory_mb=self.parse_memory_mb,
                parse_max_chars=self.parse_max_chars,
                parse_max_pages=self.parse_max_pages,
                parse_max_decompressed_bytes=self.parse_max_decompressed_bytes,
                parse_memory_enforcement=self.parse_memory_enforcement,
            )
        # If `claimed` is None (already claimed under a live lease, or
        # terminal), there is no next-row fallback for the inline host
        # (contracts §11.2 step 1's docstring) — fall through to reading
        # back whatever state the job is actually in.

        final = await self.repository.get_job(self.workspace_id, self.agent_id, job_id)
        assert final is not None
        return IngestionJob(
            id=final.id,
            # IngestionJobRow.source_version_id is nullable as of
            # TASK-0010 (sync-kind jobs have none at enqueue);
            # domain.IngestionJob still narrows it to `UUID` — this
            # runner only ever executes `kind='train'` jobs (checked by
            # the pipeline before any stage runs), which always carry
            # one.
            source_id=final.source_id,
            source_version_id=final.source_version_id,  # type: ignore[arg-type]
            # IngestionJobRow.status is plain `str` at the repository
            # layer; domain.IngestionJob narrows it to a Literal.
            status=final.status,  # type: ignore[arg-type]
            error=final.error,
            started_at=final.started_at,
            finished_at=final.finished_at,
            created_at=final.created_at,
        )
