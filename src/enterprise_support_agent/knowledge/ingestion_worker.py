"""`python -m enterprise_support_agent.knowledge.ingestion_worker` — the
compose `worker` service (TASK-0010, `docs/specs/phase2-contracts.md`
§11.2, ADR 0038). Claims one `ingestion_jobs` row under a lease, runs it
through the shared pipeline (`adapters/knowledge/ingestion_pipeline.py`),
heartbeats while it runs, and abandons the job (writing nothing further)
if the lease is lost. No FastAPI import — this composes the same pieces
`api/main.py`'s `create_app`/`_lifespan` do (settings, pool, embedding
provider), but stands entirely on its own so it can run as a separate
compose process.

Structure, per the brief:
- `WorkerDeps` bundles the repository/embedding-provider/settings a
  claim needs — constructed once in `main()`, passed to every call.
- `run_once(deps, *, lease_owner)` claims at most one job — from
  `deps.settings.knowledge_job_queue` only (TASK-0010 group (b2), the
  in-task revision of migration 0008 adding `ingestion_jobs.queue`; a
  worker never claims a row outside its own configured queue) — runs it,
  and returns whether it claimed anything — the unit `run_forever` loops
  and `tests/api/test_ingestion_worker.py` exercises directly.
- `run_forever(deps, *, lease_owner, stop)` polls `run_once` until `stop`
  is set, sleeping `knowledge_worker_poll_seconds` between empty claims
  (`asyncio.wait_for(stop.wait(), ...)`-shaped so a SIGTERM during the
  idle sleep doesn't wait out the full interval).
- `main()` wires `Settings()`, an asyncpg pool (bounds from Settings,
  same as `api/main.py`'s lifespan — never a literal), the real
  repository/embedding provider, a `lease_owner` identifying this
  process (`worker:<hostname>:<pid>`), and SIGTERM/SIGINT handlers that
  set the stop event so the current job finishes and no new one is
  claimed before exit.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

import asyncpg

from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.adapters.knowledge.chunking_fixed_window import FixedWindowChunkingStrategy
from enterprise_support_agent.adapters.knowledge.embedding_deterministic import select_embedding_provider
from enterprise_support_agent.adapters.knowledge.ingestion_pipeline import run_claimed_job
from enterprise_support_agent.adapters.knowledge.malware_scanner_none import malware_scanner_for
from enterprise_support_agent.adapters.knowledge.parser_sandbox import probe_memory_enforcement
from enterprise_support_agent.adapters.knowledge.safe_http_fetcher import safe_http_fetcher_for
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.domain.knowledge import ChunkingOptions
from enterprise_support_agent.knowledge.url_crawl import run_source_sync
from enterprise_support_agent.ports.blob_store import BlobStore
from enterprise_support_agent.ports.knowledge_ingestion import ChunkingStrategy, EmbeddingProvider
from enterprise_support_agent.ports.malware_scanner import MalwareScanner

__all__ = ["WorkerDeps", "main", "run_forever", "run_once"]

logger = logging.getLogger("enterprise_support_agent.knowledge.ingestion_worker")

# TASK-0011 (§12.4): the reconciler's per-run pagination page size — an
# internal batching detail of how `run_blob_reconcile` walks its two
# candidate lists, not a product limit (contracts §12.8 names no such
# Settings field; the ones it does name —
# KNOWLEDGE_BLOB_ORPHAN_AGE_SECONDS/KNOWLEDGE_BLOB_RECONCILE_QUEUE/
# KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS — are all threaded through
# from Settings above). Same "module-level IO/batching constant, not a
# config knob" precedent `blob_store_local.py`'s `READ_CHUNK_BYTES`
# already sets.
_RECONCILE_BATCH_LIMIT = 200


@dataclass
class WorkerDeps:
    """Everything one claim needs. A plain dataclass (not a Protocol) —
    `main()` constructs one real instance; tests construct their own with
    a fake `embedding_provider` (a real repository is still required,
    since these are `@pytest.mark.infra` proofs, per the team-lead
    brief's own split between fake-repository logic tests and real-
    Postgres claim/lease proofs)."""

    repository: AsyncpgWorkspaceAgentRepository
    embedding_provider: EmbeddingProvider
    settings: Settings
    # TASK-0011 (§12.4): threads the BlobStore through to
    # ingestion_pipeline.run_claimed_job's blob_reconcile dispatch.
    # Optional (default `None`) for the same "existing construction sites
    # outside this fence keep compiling unchanged" reasoning
    # `IngestionJobRow`'s own defaulted fields already use — a WorkerDeps
    # built without one can still claim/run 'train' jobs; claiming a real
    # 'blob_reconcile' row with `blob_store=None` fails closed inside
    # run_claimed_job (see that module's docstring), never silently.
    blob_store: BlobStore | None = None
    # TASK-0012 (§13.4/§13.5): threads the configured `MalwareScanner`
    # adapter through to `run_claimed_job`'s file-source train/rescan
    # dispatch. Same "existing construction sites outside this fence keep
    # compiling unchanged" reasoning as `blob_store` above — optional,
    # defaulted `None`; a real 'train'-on-a-file-source or 'rescan' claim
    # with `malware_scanner=None` fails closed inside run_claimed_job.
    malware_scanner: MalwareScanner | None = None


def _chunker_for(deps: WorkerDeps, job_request_id: str | None, job_id: object) -> ChunkingStrategy:
    # Mirrors routes/knowledge.py's construction of the inline host's own
    # chunker (trace_id=the request's own id) — the worker's equivalent
    # of "the request" is the claimed job itself.
    return FixedWindowChunkingStrategy(trace_id=job_request_id or str(job_id), session_id=str(job_id))


def _chunk_options_for(deps: WorkerDeps) -> ChunkingOptions:
    return ChunkingOptions(
        strategy_name="fixed_window",
        window_size=deps.settings.knowledge_chunk_window_chars,
        overlap=deps.settings.knowledge_chunk_overlap_chars,
    )


async def run_once(
    deps: WorkerDeps, *, lease_owner: str, now: Callable[[], datetime] | None = None
) -> bool:
    """Claims at most one job and runs it to a terminal state, returning
    whether a job was claimed at all (`False` means the queue was empty
    or every claimable row was exhausted-and-failed by `claim_next_job`
    itself — see `api/repository.py::_finalize_claim`).

    `now` (TASK-0011 (c) fix, 2026-08-29, EXP-0012 class): threaded
    through to `run_claimed_job`'s own `now` for `kind='blob_reconcile'`
    dispatch — this is the seam that lets an in-process test call
    `run_once(deps, lease_owner=..., now=lambda: <synthetic time>)`
    against a real `blob_reconcile` job without backdating any fixture
    row's `created_at` (a backdated row is genuinely old to every OTHER
    reader of the shared dev database using real wall-clock time,
    including the live compose `reconciler` container — see
    `run_blob_reconcile`'s own docstring). `run_forever` never passes
    this, so a real worker process always resolves it to `None` inside
    `run_claimed_job`, which means real wall-clock time — production
    behavior is unchanged."""
    claimed = await deps.repository.claim_next_job(
        lease_owner=lease_owner,
        lease_seconds=deps.settings.knowledge_job_lease_seconds,
        queue=deps.settings.knowledge_job_queue,
    )
    if claimed is None:
        return False

    job_id = claimed.job.id
    logger.info(
        "worker claimed job=%s attempt=%s kind=%s request_id=%s",
        job_id,
        claimed.job.attempt,
        claimed.job.kind,
        claimed.job.request_id,
        extra={"request_id": claimed.job.request_id or str(job_id)},
    )

    stage_task: asyncio.Task[None] = asyncio.ensure_future(
        run_claimed_job(
            claimed,
            repository=deps.repository,
            embedding_provider=deps.embedding_provider,
            chunker=_chunker_for(deps, claimed.job.request_id, job_id),
            chunk_options=_chunk_options_for(deps),
            lease_owner=lease_owner,
            # TASK-0011 (§12.4): only meaningful for a 'blob_reconcile'
            # row, which only ever lands on a worker whose
            # KNOWLEDGE_JOB_QUEUE is the reconcile queue — passed
            # unconditionally (not gated on claimed.job.kind here) since
            # run_claimed_job itself is the single place that decides
            # whether a given kind needs them.
            blob_store=deps.blob_store,
            blob_reconcile_orphan_age_seconds=deps.settings.knowledge_blob_orphan_age_seconds,
            blob_reconcile_batch_limit=_RECONCILE_BATCH_LIMIT,
            now=now() if now is not None else None,
            # TASK-0012 (§13.4/§13.5): passed unconditionally, same as
            # blob_store/the blob_reconcile params above — run_claimed_job
            # itself decides whether a given claimed row's kind/source
            # type actually needs them.
            malware_scanner=deps.malware_scanner,
            parse_timeout_s=deps.settings.knowledge_parse_timeout_s,
            parse_memory_mb=deps.settings.knowledge_parse_memory_mb,
            parse_max_chars=deps.settings.knowledge_parse_max_chars,
            parse_max_pages=deps.settings.knowledge_parse_max_pages,
            parse_max_decompressed_bytes=deps.settings.knowledge_parse_max_decompressed_bytes,
            parse_memory_enforcement=deps.settings.knowledge_parse_memory_enforcement,
            # TASK-0015 (§15.3/§15.8): the crawl's dependencies. Passed
            # unconditionally, exactly like blob_store and the parse
            # limits above — `run_claimed_job` is the single place that
            # decides whether a given claimed row's kind needs them, and
            # a worker that inspected `claimed.job.kind` here to decide
            # would be the second dispatch site ADR 0038 §2.3 exists to
            # prevent.
            #
            # `Settings` itself, not a pre-built fetcher: constructing one
            # eagerly in `main()` would make every worker process — the
            # train worker and the compose `reconciler`, neither of which
            # ever claims a `source_sync` row — refuse to START without
            # KNOWLEDGE_CRAWL_CONTACT, because `safe_http_fetcher_for`
            # demands a contact eagerly and by design (§14.10). The
            # fetcher is built inside the source_sync branch, so an
            # unattributed crawler still cannot reach the network and the
            # misconfiguration surfaces on the first crawl rather than
            # taking down unrelated workers.
            crawl_settings=deps.settings,
            # The crawl stage and the fetcher factory are passed AS
            # VALUES, and this module is where they are imported, because
            # the pipeline must not import them: `api/routes/knowledge.py`
            # reaches `ingestion_pipeline` through `ingestion_runner`, so
            # an import there — even a function-local one inside the
            # dispatch branch — makes the fetcher adapter reachable from
            # `create_app()` and changes INV-PROVIDER-0001's floor
            # (`tests/invariants/test_provider_adapters_reachable_conform.py`
            # is what caught exactly that). The worker is never imported
            # by the API, so here the imports are free. See `CrawlStage`
            # in `ingestion_pipeline.py` for the full reasoning.
            #
            # This is dependency wiring, not stage logic: `run_once`
            # decides nothing about a crawl, it only supplies what the
            # ONE dispatch site needs (ADR 0038 §2.3).
            crawl_stage=run_source_sync,
            fetcher_factory=lambda: safe_http_fetcher_for(deps.settings),
        )
    )

    async def _heartbeat_loop() -> None:
        # §11.2 step 2: renew the lease every knowledge_job_heartbeat_seconds
        # while the stage task runs. A `False` return means the lease was
        # already lost to a recovering claimant — cancel the stage task so
        # it writes nothing further (run_claimed_job's own single catch is
        # `except Exception`, never `BaseException`, so the resulting
        # CancelledError propagates out instead of being converted into a
        # mark_job_failed call).
        while True:
            await asyncio.sleep(deps.settings.knowledge_job_heartbeat_seconds)
            alive = await deps.repository.heartbeat_job(
                job_id, lease_owner=lease_owner, lease_seconds=deps.settings.knowledge_job_lease_seconds
            )
            if not alive:
                logger.warning(
                    "worker lost its lease on job=%s — cancelling the in-flight stage", job_id,
                    extra={"request_id": claimed.job.request_id or str(job_id)},
                )
                stage_task.cancel()
                return

    heartbeat_task: asyncio.Task[None] = asyncio.ensure_future(_heartbeat_loop())
    try:
        await stage_task
    except asyncio.CancelledError:
        pass
    finally:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass

    logger.info("worker finished job=%s", job_id, extra={"request_id": claimed.job.request_id or str(job_id)})
    return True


async def run_forever(deps: WorkerDeps, *, lease_owner: str, stop: asyncio.Event) -> None:
    """Loops `run_once` until `stop` is set. On SIGTERM/SIGINT (`main()`
    sets `stop` from the signal handler), the CURRENT job (if any) is
    allowed to finish — `run_once` is never interrupted mid-flight by
    `stop` alone — and no new job is claimed once `stop` is set."""
    while not stop.is_set():
        claimed_something = await run_once(deps, lease_owner=lease_owner)
        if stop.is_set():
            return
        if not claimed_something:
            try:
                await asyncio.wait_for(stop.wait(), timeout=deps.settings.knowledge_worker_poll_seconds)
            except asyncio.TimeoutError:
                pass


async def _amain(settings: Settings) -> None:
    # TASK-0012 (§13.7, in-task revision 2026-08-29): probed ONCE at
    # start, before the pool/claim loop — a worker whose configured
    # policy is 'rlimit' but whose host cannot actually install the
    # memory ceiling (e.g. this task's own Darwin/arm64 finding) refuses
    # to start with a clear error, rather than silently running every
    # parse with no memory ceiling at all. Only checked when the policy
    # IS 'rlimit': under 'none' the ceiling is deliberately skipped
    # (RLIMIT_CPU and the wall-clock kill still apply inside the child),
    # so there is nothing to probe.
    if settings.knowledge_parse_memory_enforcement == "rlimit" and not probe_memory_enforcement():
        raise SystemExit(
            "KNOWLEDGE_PARSE_MEMORY_ENFORCEMENT=rlimit but this host cannot install a memory "
            "ceiling (RLIMIT_AS/RLIMIT_DATA) in a fresh child process — refusing to start. Set "
            "KNOWLEDGE_PARSE_MEMORY_ENFORCEMENT=none (development|test only) or run on a host "
            "that supports the rlimit."
        )

    # Bounds from Settings, never a literal — same discipline as
    # api/main.py's lifespan-managed pool.
    pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
    )
    try:
        repository = AsyncpgWorkspaceAgentRepository(pool=pool)
        embedding_provider = select_embedding_provider(settings)
        # TASK-0011 (§12.4): every worker process (train worker AND the
        # compose `reconciler`, which is the same image/command with a
        # different KNOWLEDGE_JOB_QUEUE) constructs the same local
        # BlobStore from Settings — only the `reconciler` process will
        # ever actually claim a row that reads it.
        blob_store = LocalBlobStore(settings.knowledge_blob_root)
        # TASK-0012 (§13.5): every worker process likewise constructs the
        # configured MalwareScanner adapter — only a 'train'-on-a-file-
        # source or 'rescan' claim ever actually calls it.
        malware_scanner = malware_scanner_for(settings)
        deps = WorkerDeps(
            repository=repository,
            embedding_provider=embedding_provider,
            settings=settings,
            blob_store=blob_store,
            malware_scanner=malware_scanner,
        )
        lease_owner = f"worker:{socket.gethostname()}:{os.getpid()}"

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)

        logger.info("ingestion worker starting lease_owner=%s", lease_owner)
        await run_forever(deps, lease_owner=lease_owner, stop=stop)
        logger.info("ingestion worker stopped lease_owner=%s", lease_owner)
    finally:
        await pool.close()


def main() -> None:
    configure_logging()
    settings = Settings()
    asyncio.run(_amain(settings))


if __name__ == "__main__":
    main()
