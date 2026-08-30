"""`run_claimed_job` — the ONE ingestion-pipeline stage implementation
(TASK-0010, `docs/specs/phase2-contracts.md` §11.2 step 3, ADR 0038 §2.3:
"One stage implementation, two hosts"). Both `InlineIngestionRunner`
(`adapters/knowledge/ingestion_runner.py`, the dev/test fast path) and
the worker (`knowledge/ingestion_worker.py`, the compose `worker`
service) call this module and host no stage logic of their own — see
`tests/adapters/test_ingestion_runner.py`'s static AST check.

Pipeline, in order (§2/§11.2): actor guard -> unsupported-kind guard ->
[inject_failure -> chunk -> embed -> stage chunks, OR the ADR 0003 rule 2
hash short-circuit -> copy chunks] -> activate. Any exception in that
span is caught ONCE and converted to `mark_job_failed` with a
user-visible message (never a traceback) via
`adapters/knowledge/errors.py`'s closed translation table — identical
discipline to the pre-TASK-0010 `InlineIngestionRunner.run()` this was
extracted from (see git history).

The actor/correlation id are read off the CLAIMED JOB ROW
(`job.job.requested_by`/`job.job.request_id`), not from a per-caller
constructor argument: durable jobs carry their own audit identity
(§11.1), since the worker that eventually executes a row is a different
process, possibly a different run, from whatever enqueued it.

Decision, not a gap left open (TASK-0010 group (b)): `mark_job_failed`
requires a real `actor_user_id` (not `Optional`) because it writes an
audited `knowledge.train_failed` event — there is no "system" actor to
substitute (inventing one would misattribute the audit trail, which is
worse than not writing one). A claimed row with `requested_by IS NULL`
is therefore refused up front, before any repository write: the pipeline
logs and returns, leaving the row's lease to expire on its own.
`claim_next_job`'s own attempts-exhaustion branch (`_finalize_claim` in
`api/repository.py`) then fails the row with `failure_kind='lease_expired'`
via a raw `UPDATE`, with NO audit write required — the only path that
exists today for an actor-less row to ever reach a terminal state.

TASK-0010 group (b2) update (contracts §11.1's "System actor for
scheduler-enqueued rows"): the deviation described in the paragraph
below, as originally written by group (b), no longer applies.
`enqueue_due_source_syncs` (`api/repository.py`) now takes a REQUIRED
`requested_by` and `sync_due` (group (c)) passes `api/seed.py`'s seeded
`SYSTEM_USER_ID` — every scheduler-enqueued row therefore carries a real
(if privilege-less, zero-membership) actor. The actor-null guard just
below stays as written (a claimed row can still reach it defensively, and
removing a fail-closed guard because a caller currently always satisfies
it is exactly the kind of "trust the caller" reasoning this codebase
avoids elsewhere), but it is UNREACHABLE BY CONSTRUCTION for any row
`enqueue_due_source_syncs` inserts: such a row now hits the kind guard
next and is failed with `unsupported_job_kind`, audited as the system
actor, exactly as §11.4 originally specified — never left to burn
`max_attempts` into `lease_expired`. The original paragraph is kept below
for the historical record of why the deviation existed between groups
(b) and (b2):

This was a real, intentional deviation from contracts §11.4's "a worker
that claims a `source_sync`/`agent_sync` row before TASK-0015/0016 land
fails it with `unsupported_job_kind`": `enqueue_due_source_syncs`
(`api/repository.py`) inserted every `source_sync` row with `requested_by`
left NULL (no enqueuing actor — the nightly scheduler had none), so ALL
such rows hit the actor guard first and never reached the kind guard to
receive that specific, audited failure. They still terminated, just via
`lease_expired` after `max_attempts` rather than immediately via
`unsupported_job_kind` — recorded here, not silently patched around,
because fixing it required either giving `mark_job_failed` an optional
actor or giving the scheduler a system-actor identity, and
`api/repository.py` was outside group (b)'s scope fence. Group (b2)
above is where that got revisited.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timezone
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    # TASK-0015 (§15.3): type-only, and that is load-bearing. See
    # `CrawlStage` below for why this module must not import the crawl
    # stage or the fetcher adapter AT ALL, even function-locally.
    from enterprise_support_agent.api.config import Settings

from enterprise_support_agent.adapters.knowledge.blob_reconciler import (
    RepositoryForReconciler,
    run_blob_reconcile,
)
from enterprise_support_agent.adapters.knowledge.errors import (
    IngestionFailureInjected,
    IngestionFailureKind,
    _Kind,
    classify,
    translate,
)
from enterprise_support_agent.api.repository import (
    ClaimedJob,
    IngestionJobRow,
    KnowledgeSourceRow,
    SourceVersionRow,
)
from enterprise_support_agent.domain.knowledge import AuditEventSpec, BlobRow, ChunkingOptions
from enterprise_support_agent.ports.blob_store import BlobStore
from enterprise_support_agent.ports.knowledge_ingestion import ChunkingStrategy, EmbeddingProvider
from enterprise_support_agent.ports.malware_scanner import MalwareScanner

__all__ = ["SUPPORTED_JOB_KINDS", "run_claimed_job"]

logger = logging.getLogger("enterprise_support_agent.adapters.knowledge")

# TASK-0015 (§15.6): "source_sync" added — the kind that actually runs a
# crawl, dispatched (like "blob_reconcile") BEFORE the train-shaped
# source/version loading below, because a `source_sync` row carries
# `source_version_id = NULL` at enqueue time (migration 0008) and CREATES
# its snapshot version itself.
#
# "agent_sync" is deliberately NOT here, and that is a decision, not an
# omission. §15.6: "`agent_sync` — the name of a REQUEST, not of a job.
# Decided 2026-08-30: the sync route fans out directly to one
# `source_sync` row per eligible URL source of the agent, and no
# `agent_sync` row is ever persisted. `agent_sync` is therefore NOT added
# to the worker's closed supported-kind set — there is no `agent_sync`
# row for a worker to claim, so there is no half-finished fan-out to
# resume after a crash, and no second place where the same fan-out could
# be performed differently."
#
# This supersedes the TASK-0015.3 brief's own paragraph, which suggested
# adding both kinds; §15 wins by that brief's stated precedence rule and
# the difference was reported rather than resolved silently. Migration
# 0010's `ingestion_jobs_kind_check` still ADMITS the value 'agent_sync',
# so such a row remains writable by an older deployment or by hand — it
# falls through to the unsupported-kind guard below and is failed closed
# and audited on its first claim, which
# `tests/api/test_ingestion_worker.py::
# test_run_once_fails_an_agent_sync_row_with_unsupported_job_kind_as_the_system_actor`
# pins.
#
# TASK-0011 (§12.4): "blob_reconcile" added — dispatched BEFORE the
# source/version loading below (a blob_reconcile row's source_id is
# NULL), through its own repository/blob-store/Settings-bound stage
# module (adapters/knowledge/blob_reconciler.py), never the
# train-shaped get_source/get_source_version/activate_version path.
# TASK-0012 (§13.5): "rescan" added — a file-source-only kind that runs
# ONLY the load/read/scan stages (never parse/chunk/embed/stage/activate)
# over the SAME train-shaped get_source/get_source_version path below.
SUPPORTED_JOB_KINDS = ("train", "blob_reconcile", "rescan", "source_sync")


# TASK-0015 (§15.3): the crawl stage, as a CALLABLE this module is given
# rather than a module it imports.
#
# This indirection is not decoration. `api/routes/knowledge.py` reaches
# this module through `ingestion_runner.py`, so anything importable from
# here is reachable from `create_app()` — and
# `tests/invariants/test_provider_adapters_reachable_conform.py` pins the
# exact set of provider adapters that reachability admits. Importing
# `knowledge/url_crawl.py` here, even function-locally inside the
# dispatch branch (which is what the first implementation of this branch
# did, and what that invariant caught), pulls in
# `safe_http_fetcher.py` -> `url_resolver_system.py`/
# `url_connector_socket.py` and wires `PolicyEnforcingHttpFetcher`,
# `SystemResolver`, `SocketConnector` and `AsyncioStream` into the API
# process's reachable floor. `safe_http_fetcher_for`'s own docstring
# names that outcome as the thing to avoid: "wiring an adapter into the
# API process changes INV-PROVIDER-0001's reachable floor, which is a
# claim this task has no conformance proof for."
#
# The worker (`knowledge/ingestion_worker.py`) — which the API never
# imports — supplies both this callable and the fetcher factory. The
# dispatch itself stays HERE, so ADR 0038 §2.3's "one stage
# implementation, two hosts" still holds: there is one place that decides
# what a claimed `source_sync` row does, and it is this branch.
CrawlStage = Callable[..., Awaitable[Any]]


class _RepositoryForPipeline(Protocol):
    """The exact subset of `api.repository.WorkspaceAgentRepository` this
    module depends on — narrow, structural, mirrors the discipline
    `ingestion_runner.py`'s own `_RepositoryForIngestion` already used
    pre-TASK-0010 (see that module's docstring for the reasoning)."""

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

    # TASK-0012 (§13.4/§13.5): the file-source scan/parse writes, declared
    # directly here (not cast at the call site the way `mark_job_succeeded`
    # is below) because — unlike `blob_reconcile`/`rescan`'s job-success
    # write — these ARE reached by the 'train' kind, which both hosts
    # (the worker AND `InlineIngestionRunner`) already run through this
    # exact Protocol. Widening it here means `ingestion_runner.py`'s own
    # narrower `_RepositoryForIngestion` Protocol must gain the identical
    # three methods too (it does — see that module).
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

    # Deliberately NOT extended with blob_reconciler.py's
    # `_RepositoryForReconciler` methods (list_stale_unfinalized_blobs /
    # list_finalized_blobs / mark_blob_deleted_and_release /
    # mark_blob_orphaned) or with `mark_job_succeeded` below: widening
    # THIS Protocol's structural surface would also widen what
    # `ingestion_runner.py`'s own narrower `_RepositoryForIngestion` (out
    # of this task's scope fence) must satisfy to keep passing its
    # repository to `run_claimed_job` — every 'train' call site would
    # need those methods added too, purely for a kind ('blob_reconcile')
    # it never claims. The dispatch below casts `repository` directly to
    # `RepositoryForReconciler` (from `blob_reconciler.py`) and to
    # `_RepositoryForJobSuccess` below instead — both are safe
    # because the real `AsyncpgWorkspaceAgentRepository` now implements
    # every method either one names.


class _RepositoryForJobSuccess(Protocol):
    """The lease-guarded job-success write both `blob_reconcile` AND
    (TASK-0012, §13.5) `rescan` need — renamed from
    `_RepositoryForJobSuccess` (blob_reconcile was its only
    caller before this task) since the write itself is kind-agnostic;
    `mark_job_succeeded`
    writes `status -> 'succeeded'` guarded by `id = job_id AND
    lease_owner = lease_owner AND status = 'running'` (same shape
    `activate_version`'s own job-success UPDATE uses), and, in the SAME
    transaction, one `audit_events` row per entry in `audit_events`
    (contracts: "one row per touched workspace" — `audit_events.
    workspace_id` is `NOT NULL`; a single reconcile run spans
    workspaces). Returns whether it actually wrote (a lost lease returns
    `False`, writing nothing further) — the dispatch below then falls
    through to the same `mark_job_failed` path any other stage failure
    uses, since "the job's success write lost the race" is not a
    reconciler-logic failure. Implemented on `AsyncpgWorkspaceAgentRepository`
    (`api/repository.py`).

    Deliberately kept OUT of `_RepositoryForPipeline` above, same reason
    as `RepositoryForReconciler`'s cast just below: `ingestion_runner.py`'s
    narrower `_RepositoryForIngestion` Protocol (out of this task's scope
    fence) is checked structurally against `_RepositoryForPipeline` at
    its own call site and has nothing to do with `blob_reconcile`; adding
    this method there would force every 'train' call site to satisfy it
    too. `cast` at the one call site below is the narrow, visible way to
    depend on this without widening `_RepositoryForPipeline`'s own
    contract."""

    async def mark_job_succeeded(
        self,
        job_id: uuid.UUID,
        *,
        lease_owner: str,
        actor_user_id: uuid.UUID,
        request_id: str,
        audit_events: list[AuditEventSpec],
    ) -> bool: ...


async def _run_rescan(
    repository: _RepositoryForPipeline,
    *,
    blob_store: BlobStore | None,
    malware_scanner: MalwareScanner | None,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    source_version_id: uuid.UUID,
    version: SourceVersionRow,
    job_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    request_id: str,
    lease_owner: str,
    now: datetime | None,
) -> None:
    """§13.5: a rescan job's own steps 1-3 (load/read/scan) — never
    parse, never touch `content`/chunks/activation. `version` is already
    loaded by the caller (`run_claimed_job`); every branch below writes a
    terminal state directly (`mark_job_failed` or the lease-guarded
    `mark_job_succeeded`) — any exception raised here propagates to the
    caller's own single `except Exception` (module docstring)."""
    if version.blob_id is None:
        raise ValueError(f"rescan job {job_id} names version {source_version_id} with no blob_id")
    blob = await repository.get_blob(workspace_id, agent_id, version.blob_id)
    if blob is None or blob.state != "finalized":
        await repository.mark_job_failed(
            job_id,
            error=translate(IngestionFailureKind.BLOB_NOT_AVAILABLE, request_id),
            failure_kind=IngestionFailureKind.BLOB_NOT_AVAILABLE,
            actor_user_id=actor_user_id,
            request_id=request_id,
            lease_owner=lease_owner,
        )
        return
    if blob_store is None or malware_scanner is None:
        raise RuntimeError(
            "rescan job claimed but run_claimed_job was not given blob_store/malware_scanner — "
            "the host (worker deps) must thread these through from Settings for this kind"
        )
    # Function-local import: keeps parser_sandbox/file_processing out of
    # the API process's static import graph — this branch is only ever
    # reached by the WORKER (rescan is enqueue-only from the route,
    # `INV-KNOW-0004`; never run by `InlineIngestionRunner`). Reuses
    # `file_processing.py`'s own bounded buffering helper rather than
    # calling `blob_store.open_read` a second, new call site here —
    # `open_read`'s closed allowlist (§13.8) stays "download route +
    # file_processing.py" exactly.
    from enterprise_support_agent.adapters.knowledge.file_processing import _buffer_at_most

    byte_size = blob.actual_bytes if blob.actual_bytes is not None else (version.byte_size or 0)
    data = await _buffer_at_most(blob_store, blob.key, byte_size=byte_size)
    if data is None:
        await repository.mark_job_failed(
            job_id,
            error=translate(IngestionFailureKind.INTERNAL, request_id),
            failure_kind=IngestionFailureKind.INTERNAL,
            actor_user_id=actor_user_id,
            request_id=request_id,
            lease_owner=lease_owner,
        )
        return

    scan_result = await malware_scanner.scan(data)
    scanned_at = now if now is not None else datetime.now(timezone.utc)
    scan_ok = await repository.record_scan_result(
        source_version_id,
        scan_status=scan_result.status,
        scan_engine=scan_result.engine,
        scan_signature_version=scan_result.signature_version,
        scanned_at=scanned_at,
        job_id=job_id,
        lease_owner=lease_owner,
    )
    if not scan_ok:
        logger.warning(
            "rescan job %s lost its lease before the scan write — abandoning, writing nothing further",
            job_id,
            extra={"request_id": request_id},
        )
        return

    audit_events = [
        AuditEventSpec(
            workspace_id=workspace_id,
            action="knowledge.rescan",
            after={"version_id": str(source_version_id), "scan_status": scan_result.status},
        )
    ]
    if scan_result.status == "flagged":
        # §13.5: "leaves it active ... and audits scan_flagged" — a
        # rescan that flags a version still SUCCEEDS the job (no
        # mark_job_failed involved), so this rides along on the SAME
        # mark_job_succeeded call as knowledge.rescan above.
        audit_events.append(
            AuditEventSpec(
                workspace_id=workspace_id,
                action="knowledge_source.scan_flagged",
                after={
                    "version_id": str(source_version_id),
                    "scan_engine": scan_result.engine,
                    "scan_signature_version": scan_result.signature_version,
                },
            )
        )
    job_success_repo = cast(_RepositoryForJobSuccess, repository)
    succeeded = await job_success_repo.mark_job_succeeded(
        job_id,
        lease_owner=lease_owner,
        actor_user_id=actor_user_id,
        request_id=request_id,
        audit_events=audit_events,
    )
    if not succeeded:
        logger.warning(
            "rescan job %s lost its lease before the success write — leaving it for a "
            "recovering claimant, writing nothing further",
            job_id,
            extra={"request_id": request_id},
        )


async def _run_file_train_prestage(
    repository: _RepositoryForPipeline,
    *,
    blob_store: BlobStore | None,
    malware_scanner: MalwareScanner | None,
    parse_timeout_s: int | None,
    parse_memory_mb: int | None,
    parse_max_chars: int | None,
    parse_max_pages: int | None,
    parse_max_decompressed_bytes: int | None,
    parse_memory_enforcement: str | None,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    source_version_id: uuid.UUID,
    version: SourceVersionRow,
    job_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    request_id: str,
    lease_owner: str,
    now: datetime | None,
) -> SourceVersionRow | None:
    """§13.4 steps 1-5 for a `source_type = 'file'` train job. Returns the
    RE-READ version (its `content` now populated, one way or another) for
    the caller to fall through into the existing chunk/embed/stage/
    activate stages (step 6, unchanged) — or `None` when this pre-stage
    already reached a terminal state itself (a translated
    `mark_job_failed`) or hit a lost lease with nothing further to write
    (INV-KNOW-0003), either of which means the caller must stop."""
    if version.blob_id is None:
        raise ValueError(f"file source version {source_version_id} has no blob_id")
    blob = await repository.get_blob(workspace_id, agent_id, version.blob_id)
    if blob is None or blob.state != "finalized":
        await repository.mark_job_failed(
            job_id,
            error=translate(IngestionFailureKind.BLOB_NOT_AVAILABLE, request_id),
            failure_kind=IngestionFailureKind.BLOB_NOT_AVAILABLE,
            actor_user_id=actor_user_id,
            request_id=request_id,
            lease_owner=lease_owner,
        )
        return None

    if (
        blob_store is None
        or malware_scanner is None
        or parse_timeout_s is None
        or parse_memory_mb is None
        or parse_max_chars is None
        or parse_max_pages is None
        or parse_max_decompressed_bytes is None
        or parse_memory_enforcement is None
    ):
        raise RuntimeError(
            "file-source train job claimed but run_claimed_job was not given the "
            "blob_store/malware_scanner/parse-limit dependencies the host must thread "
            "through from Settings for a file source (contracts §13.4)"
        )

    # Function-local import: keeps parser_sandbox/file_processing out of
    # the API process's static import graph. `InlineIngestionRunner` (the
    # dev/test inline host) DOES reach this branch — unlike the rescan
    # helper above — so this import only staying safe for the API
    # process depends on it being function-local here too.
    from enterprise_support_agent.adapters.knowledge.file_processing import (
        process_file_bytes_for_version,
    )

    # Review fix (2026-08-29): §13.4 step 4 — "skip to 6" means skip
    # PARSING, decided BEFORE the call below, not discarded after it.
    # `already_parsed` (a re-claim after an earlier claimant's
    # `record_parse_result` already landed) means `parse=False`: the
    # scan below still runs (step 3 is unconditional every claim), but
    # the hostile bytes are never handed to `parse_in_child` a second
    # time.
    already_parsed = version.content != ""
    byte_size = blob.actual_bytes if blob.actual_bytes is not None else (version.byte_size or 0)
    processed = await process_file_bytes_for_version(
        blob_store,
        blob.key,
        version.mime_type or blob.content_type,
        byte_size,
        malware_scanner,
        parse=not already_parsed,
        parse_timeout_s=parse_timeout_s,
        parse_memory_mb=parse_memory_mb,
        parse_max_chars=parse_max_chars,
        parse_max_pages=parse_max_pages,
        parse_max_decompressed_bytes=parse_max_decompressed_bytes,
        parse_memory_enforcement=parse_memory_enforcement,
    )
    scan_moment = now if now is not None else datetime.now(timezone.utc)

    if processed.scan is not None:
        scan_ok = await repository.record_scan_result(
            source_version_id,
            scan_status=processed.scan.status,
            scan_engine=processed.scan.engine,
            scan_signature_version=processed.scan.signature_version,
            scanned_at=scan_moment,
            job_id=job_id,
            lease_owner=lease_owner,
        )
        if not scan_ok:
            logger.warning(
                "train job %s lost its lease before the scan write — abandoning, writing nothing further",
                job_id,
                extra={"request_id": request_id},
            )
            return None
        if processed.scan.status == "flagged":
            # §13.4 step 3: the parser never sees the bytes — stop here,
            # with the SAME mark_job_failed call also writing the
            # scan_flagged audit event (extra_audit_events).
            await repository.mark_job_failed(
                job_id,
                error=translate(IngestionFailureKind.MALWARE_FLAGGED, request_id),
                failure_kind=IngestionFailureKind.MALWARE_FLAGGED,
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
                extra_audit_events=[
                    AuditEventSpec(
                        workspace_id=workspace_id,
                        action="knowledge_source.scan_flagged",
                        after={
                            "version_id": str(source_version_id),
                            "scan_engine": processed.scan.engine,
                            "scan_signature_version": processed.scan.signature_version,
                        },
                    )
                ],
            )
            return None

    if version.content == "":
        # §13.4 step 4: not yet parsed (or a re-claim before a scan even
        # landed) — apply this call's own parse result.
        if processed.error is not None:
            # `ParseError.kind` is typed as plain `str` at its own
            # definition (`parser_sandbox.py` does not import this
            # module's closed `_Kind` Literal — group (c)'s own module
            # stays decoupled from the translation table) but is always
            # one of `IngestionFailureKind`'s eight new members in
            # practice (its only producers, `parser_policy.check_policy`/
            # `parse_in_child`, only ever construct it with one of those);
            # `cast`, not a runtime check, matches this module's existing
            # `IngestionFailureKind.ACTIVATION_LOST`-shaped direct-kind
            # calls to `translate` elsewhere in this file.
            failure_kind = cast(_Kind, processed.error.kind)
            await repository.mark_job_failed(
                job_id,
                error=translate(failure_kind, request_id),
                failure_kind=failure_kind,
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
            )
            return None
        assert processed.text is not None  # ProcessedFile: exactly one of text/error is non-None
        content_sha256 = hashlib.sha256(processed.text.encode("utf-8")).hexdigest()
        await repository.record_parse_result(
            source_version_id,
            content=processed.text,
            content_sha256=content_sha256,
            job_id=job_id,
            lease_owner=lease_owner,
            now=scan_moment,
        )
    # else: version.content already non-empty (a re-claim after an
    # earlier claimant parsed) — this call's own parse result (if any) is
    # discarded; re-read below picks up whatever content actually landed.

    reread = await repository.get_source_version(workspace_id, agent_id, source_id, source_version_id)
    if reread is None or reread.content == "":
        # Lost lease before the one-shot write landed (ours or an
        # earlier claimant's) — stop writing further (INV-KNOW-0003).
        return None
    return reread


async def run_claimed_job(
    job: ClaimedJob,
    *,
    repository: _RepositoryForPipeline,
    embedding_provider: EmbeddingProvider,
    chunker: ChunkingStrategy,
    chunk_options: ChunkingOptions,
    lease_owner: str,
    # TASK-0011 (§12.4). Optional (default `None`), NOT because the
    # reconciler stage is allowed a baked-in literal for any of these —
    # it never uses one; each is required at the point it is actually
    # read, just below the dispatch branch — but because widening these
    # three params to non-optional would break `ingestion_runner.py`'s
    # existing inline-host call site (out of this task's scope fence,
    # §12.4's own "train worker never sees it" queue-partition also means
    # the inline dev/test host is never legitimately handed a
    # blob_reconcile row either). A caller that DOES dispatch a
    # blob_reconcile row without supplying all three gets an immediate,
    # explicit `RuntimeError` below — never a silently substituted
    # default.
    blob_store: BlobStore | None = None,
    blob_reconcile_orphan_age_seconds: int | None = None,
    blob_reconcile_batch_limit: int | None = None,
    # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): threaded through to
    # `run_blob_reconcile`'s own required `now`. Optional here (unlike
    # `run_blob_reconcile`'s own param) for the same reason the three
    # params above are optional — widening this to required would break
    # every 'train' call site, which has no reconcile-shaped `now` to
    # supply and does not need one. `None` (every real worker/inline host
    # call for a 'train' row, and the default for anyone who forgets it
    # on a 'blob_reconcile' row) means "real wall clock", resolved HERE
    # rather than defaulted inside `run_blob_reconcile` itself — that
    # method's own "no literal limits" discipline is for callers that
    # HAVE a `now` to supply, not an excuse to smuggle a hidden default
    # back in one layer up.
    now: datetime | None = None,
    # TASK-0012 (§13.4/§13.5): the file-source scan/parse dependencies —
    # optional for the identical reason `blob_store` above is: widening
    # any of these to required would break every existing 'train'-on-a-
    # text/qa-source call site, which never touches a file and does not
    # need one. A 'train' row for a `source_type = 'file'` source, or any
    # 'rescan' row, that reaches this function without every dependency
    # its own branch needs gets an immediate, explicit `RuntimeError`
    # below (caught by the same single `except Exception` every other
    # stage failure already uses) — never a silently substituted default.
    malware_scanner: MalwareScanner | None = None,
    parse_timeout_s: int | None = None,
    parse_memory_mb: int | None = None,
    parse_max_chars: int | None = None,
    parse_max_pages: int | None = None,
    parse_max_decompressed_bytes: int | None = None,
    parse_memory_enforcement: str | None = None,
    # TASK-0015 (§15.3/§15.8): the crawl dependencies, all three
    # INJECTED rather than imported — see `CrawlStage` above for why that
    # is a hard requirement of this module and not a style choice.
    # `crawl_settings` is the whole `Settings` object rather than a dozen
    # unpacked crawl fields — the crawl reads eleven of them (concurrency, per-host,
    # attempts, wall clock, max pages, max body bytes, max redirects, and
    # the five parse limits it hands to the sandbox), and threading each
    # one through as its own optional parameter would make this signature
    # the place a future crawl setting gets forgotten.
    #
    # Optional (default `None`) for the identical reason `blob_store` and
    # the parse limits above are: widening either to required would break
    # every existing 'train' call site, which has no crawl to run. A
    # 'source_sync' row that reaches this function without `crawl_settings`
    # gets an immediate, explicit `RuntimeError` in its own branch below,
    # caught by the same single `except Exception` every other stage
    # failure already uses — never a silently substituted default.
    #
    # `fetcher_factory` is called ONLY inside the source_sync branch, and
    # it is a factory rather than a fetcher so that a worker which never
    # claims a crawl is not forced to satisfy §14.10's eager contact
    # requirement at startup. It exists so a test can inject a fake
    # WITHOUT the policy path changing (EXP-0013, and
    # `safe_http_fetcher_for`'s own resolver/connector seams) — it is NOT
    # an env-selected bypass: there is no setting that changes which
    # fetcher is used, only a parameter a caller in-process can pass.
    crawl_settings: "Settings | None" = None,
    crawl_stage: CrawlStage | None = None,
    fetcher_factory: Callable[[], object] | None = None,
) -> None:
    row: IngestionJobRow = job.job
    workspace_id = job.workspace_id
    agent_id = job.agent_id
    job_id = row.id
    actor_user_id = row.requested_by
    # `request_id` is nullable at the row level (module docstring above);
    # `translate`/logging still need a support code, so this falls back
    # to the job id — same fallback `_finalize_claim` uses in
    # api/repository.py for the identical reason.
    request_id = row.request_id or str(job_id)

    if actor_user_id is None:
        logger.error(
            "ingestion job %s has no requested_by (kind=%s) — refusing to run; leaving the lease "
            "to expire so claim_next_job's own attempts-exhaustion path fails it without an audit actor",
            job_id,
            row.kind,
            extra={"request_id": request_id},
        )
        return

    if row.kind not in SUPPORTED_JOB_KINDS:
        logger.error(
            "ingestion job %s has unsupported kind %r for this deployment", job_id, row.kind,
            extra={"request_id": request_id},
        )
        await repository.mark_job_failed(
            job_id,
            error=translate(IngestionFailureKind.UNSUPPORTED_JOB_KIND, request_id),
            failure_kind=IngestionFailureKind.UNSUPPORTED_JOB_KIND,
            actor_user_id=actor_user_id,
            request_id=request_id,
            lease_owner=lease_owner,
        )
        return

    if row.kind == "blob_reconcile":
        # §12.4: dispatched BEFORE any source/version loading below — a
        # blob_reconcile row's source_id is NULL (migration 0009's CHECK),
        # so get_source/get_source_version would raise on it. Every
        # exception in this branch (including the RuntimeError below for
        # a mis-wired host) is caught by the SAME single `except
        # Exception` this function already uses for every other stage
        # failure, so a mis-wired host fails the job with a translated
        # message rather than a bare traceback.
        try:
            if blob_store is None or blob_reconcile_orphan_age_seconds is None or blob_reconcile_batch_limit is None:
                raise RuntimeError(
                    "blob_reconcile job claimed but run_claimed_job was not given blob_store/"
                    "blob_reconcile_orphan_age_seconds/blob_reconcile_batch_limit — the host "
                    "(worker deps) must thread these through from Settings for this kind"
                )
            # TASK-0011 (g) fix (EXP-0012 class): the job's own scope, read back off
            # `progress` (the only place a `blob_reconcile` row — source_id always NULL
            # — can carry one; see `enqueue_blob_reconcile`'s docstring in
            # api/repository.py). `{}` (the compose scheduler's own production enqueue,
            # or any pre-fix row) means "every workspace", matching prior behavior
            # exactly; a concrete id scopes this dispatch to just that workspace.
            reconcile_workspace_id_raw = row.progress.get("workspace_id")
            reconcile_workspace_id = (
                uuid.UUID(reconcile_workspace_id_raw) if isinstance(reconcile_workspace_id_raw, str) else None
            )
            counts_by_workspace = await run_blob_reconcile(
                cast(RepositoryForReconciler, repository),
                blob_store,
                orphan_age_seconds=blob_reconcile_orphan_age_seconds,
                batch_limit=blob_reconcile_batch_limit,
                now=now if now is not None else datetime.now(timezone.utc),
                workspace_id=reconcile_workspace_id,
            )
            # `cast`, not a structural Protocol member — see
            # `_RepositoryForJobSuccess`'s docstring above for
            # why (isolating `ingestion_runner.py`'s narrower Protocol
            # from a method 'train' jobs never call).
            reconcile_repo = cast(_RepositoryForJobSuccess, repository)
            succeeded = await reconcile_repo.mark_job_succeeded(
                job_id,
                lease_owner=lease_owner,
                actor_user_id=actor_user_id,
                request_id=request_id,
                audit_events=[
                    AuditEventSpec(workspace_id=workspace_id, action="knowledge.blob_reconcile", after=counts.as_dict())
                    for workspace_id, counts in counts_by_workspace.items()
                ],
            )
            if not succeeded:
                logger.warning(
                    "blob_reconcile job %s lost its lease before the success write — leaving it "
                    "for a recovering claimant, writing nothing further",
                    job_id,
                    extra={"request_id": request_id},
                )
        except Exception as exc:  # noqa: BLE001 - identical discipline to the outer catch below
            logger.exception(
                "blob_reconcile job %s failed (%s)", job_id, type(exc).__name__,
                extra={"request_id": request_id},
            )
            await repository.mark_job_failed(
                job_id,
                error=translate(exc, request_id),
                failure_kind=classify(exc),
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
            )
        return

    if row.kind == "source_sync":
        # §15.3/§15.8: dispatched BEFORE the train-shaped source/version
        # loading below, for the same reason `blob_reconcile` is — a
        # `source_sync` row carries `source_version_id = NULL` (migration
        # 0008) and CREATES its own snapshot version, so the
        # `get_source_version` below would raise on it.
        #
        # This branch stays deliberately thin. Every crawl decision lives
        # in `knowledge/url_crawl.py`; what happens here is dependency
        # resolution and the one translated terminal write, which is the
        # same division of labour `_run_rescan` and `run_blob_reconcile`
        # already follow (ADR 0038 §2.3: one stage implementation, two
        # hosts).
        try:
            if crawl_settings is None or crawl_stage is None or fetcher_factory is None:
                raise RuntimeError(
                    "source_sync job claimed but run_claimed_job was not given crawl_settings/"
                    "crawl_stage/fetcher_factory — the host (worker deps) must thread these "
                    "through for this kind"
                )
            result = await crawl_stage(
                job,
                # `Any`, not a named Protocol: `url_crawl`'s own
                # `_RepositoryForCrawl` is exactly the structural subset
                # this call needs, but importing it here at module level
                # would drag `url_crawl` (and the fetcher adapter behind
                # it) back into the static import graph this branch's
                # function-local imports exist to keep it out of. The
                # real `AsyncpgWorkspaceAgentRepository` satisfies that
                # Protocol and `url_crawl`'s own signature checks it at
                # the definition site, so nothing is unchecked — only
                # this one hand-off is.
                repository=cast(Any, repository),
                settings=crawl_settings,
                # Built HERE, not by the host at construction time:
                # `safe_http_fetcher_for` refuses eagerly without
                # KNOWLEDGE_CRAWL_CONTACT (§14.10), and every worker
                # process — including the compose `reconciler`, which
                # never claims a source_sync row — would otherwise refuse
                # to start over a setting it does not use.
                fetcher=fetcher_factory(),
                embedding_provider=embedding_provider,
                chunker=chunker,
                chunk_options=chunk_options,
                lease_owner=lease_owner,
                # A real clock, resolved HERE rather than defaulted inside
                # `run_source_sync` — same discipline as `now` for
                # `blob_reconcile` above: a stage module that supplies its
                # own hidden clock default is not injectable, it just
                # looks injectable.
                now=lambda: datetime.now(timezone.utc),
            )
            if result is None:
                # The crawl lost its lease and stopped, having written
                # nothing further (INV-KNOW-0003). There is no terminal
                # state to write here either: the row belongs to a
                # recovering claimant now, and `mark_job_failed` would at
                # best be a no-op against its own lease guard and at
                # worst a claim about a job this process no longer owns.
                logger.warning(
                    "source_sync job %s lost its lease mid-crawl — abandoned, writing nothing further",
                    job_id,
                    extra={"request_id": request_id},
                )
                return
            logger.info(
                "source_sync job %s built snapshot %s (%s reused, %s fetched, %s failed)",
                job_id,
                result.source_version_id,
                result.reused,
                result.fetched,
                len(result.failures),
                extra={"request_id": request_id},
            )
            # No `mark_job_succeeded` call: `activate_version` inside
            # `run_source_sync` IS the job-success write, exactly as it is
            # for 'train' (see `mark_job_succeeded`'s docstring — it
            # exists for kinds that have no "activate a version" to
            # piggyback on, and a crawl has one).
        except Exception as exc:  # noqa: BLE001 - identical discipline to the outer catch below
            logger.exception(
                "source_sync job %s failed (%s)", job_id, type(exc).__name__,
                extra={"request_id": request_id},
            )
            await repository.mark_job_failed(
                job_id,
                error=translate(exc, request_id),
                failure_kind=classify(exc),
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
            )
        return

    # TASK-0011 (`docs/specs/phase2-contracts.md` §12.4): ClaimedJob.
    # workspace_id/agent_id widened to `| None` because the claim query's
    # join to knowledge_sources became a LEFT JOIN — needed for a
    # blob_reconcile row (source_id NULL), which is NOT one of
    # SUPPORTED_JOB_KINDS above and so never reaches this point. Every
    # kind this function actually runs always names a source (0006/0008's
    # CHECKs), so workspace_id/agent_id are never actually None here — no
    # behaviour change from before the widening, only the type-narrowing
    # `cast` mypy now needs. If a future kind ever reached this point with
    # a genuinely missing source, the None would surface immediately as a
    # 404-shaped `ValueError` from `get_source` below, not silently.
    workspace_id = cast(uuid.UUID, workspace_id)
    agent_id = cast(uuid.UUID, agent_id)

    source_id = row.source_id
    source_version_id = row.source_version_id

    try:
        # §11.2 step 4 / §10: the persisted flag (arms via a job the
        # enqueuing caller inserted with inject_failure=True) — caught the
        # same as any other pipeline-stage failure below.
        if row.inject_failure:
            raise IngestionFailureInjected("KNOWLEDGE_INGESTION_FAILURE_INJECTION=true")

        if source_version_id is None:
            # A 'train' job always carries one (migration 0008's CHECK);
            # defensive only — SUPPORTED_JOB_KINDS already excludes the
            # kinds that can legitimately have none.
            raise ValueError(f"ingestion job {job_id} has no source_version_id (kind={row.kind!r})")

        source = await repository.get_source(workspace_id, agent_id, source_id)
        if source is None:
            raise ValueError(f"no such source {source_id}")
        # Read BEFORE any mutation — this is exactly the CAS's
        # `expected_previous` (§2): the version that was active when this
        # run started, not whatever's active by the time
        # activate_version's own transaction runs.
        expected_previous = source.active_version_id
        active_summary = source.active_version

        version = await repository.get_source_version(workspace_id, agent_id, source_id, source_version_id)
        if version is None:
            raise ValueError(f"no such source version {source_version_id}")

        if row.kind == "rescan":
            # §13.5: steps 1-3 only — load/read/scan, never parse or
            # touch content/chunks/activation. `expected_previous`/
            # `active_summary` above are computed but unused on this
            # branch (rescan never activates anything).
            await _run_rescan(
                repository,
                blob_store=blob_store,
                malware_scanner=malware_scanner,
                workspace_id=workspace_id,
                agent_id=agent_id,
                source_id=source_id,
                source_version_id=source_version_id,
                version=version,
                job_id=job_id,
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
                now=now,
            )
            return

        if source.source_type == "file":
            version = await _run_file_train_prestage(
                repository,
                blob_store=blob_store,
                malware_scanner=malware_scanner,
                parse_timeout_s=parse_timeout_s,
                parse_memory_mb=parse_memory_mb,
                parse_max_chars=parse_max_chars,
                parse_max_pages=parse_max_pages,
                parse_max_decompressed_bytes=parse_max_decompressed_bytes,
                parse_memory_enforcement=parse_memory_enforcement,
                workspace_id=workspace_id,
                agent_id=agent_id,
                source_id=source_id,
                source_version_id=source_version_id,
                version=version,
                job_id=job_id,
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
                now=now,
            )
            if version is None:
                # The pre-stage already wrote a terminal `mark_job_failed`
                # (a translated kind) or hit a lost lease with nothing
                # further to write (INV-KNOW-0003) — either way, stop.
                return

        # ADR 0003 rule 2 hash short-circuit: identical sanitized content
        # as the currently-active version skips straight to activation
        # without re-chunking/re-embedding.
        already_current = (
            active_summary is not None and version.content_sha256 == active_summary.content_sha256
        )
        if already_current:
            # "skip re-embedding", never "serve nothing": retrieval (§4)
            # joins knowledge_chunks on the ACTIVE version id, so the new
            # version needs its own chunk rows even when their content is
            # byte-identical to the version it's replacing.
            assert expected_previous is not None  # already_current implies active_summary is not None
            await repository.copy_chunks(
                workspace_id,
                agent_id,
                source_id,
                from_version_id=expected_previous,
                to_version_id=source_version_id,
            )
        else:
            chunk_texts = chunker.chunk(version.content, chunk_options)
            if chunk_texts:
                embeddings = await embedding_provider.embed(chunk_texts)
                await repository.stage_chunks(
                    source_version_id,
                    [
                        (ordinal, text, embedding)
                        for ordinal, (text, embedding) in enumerate(zip(chunk_texts, embeddings))
                    ],
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    source_id=source_id,
                )

        activated = await repository.activate_version(
            workspace_id,
            source_id,
            source_version_id,
            expected_previous=expected_previous,
            actor_user_id=actor_user_id,
            request_id=request_id,
            job_id=job_id,
            lease_owner=lease_owner,
        )
        if not activated:
            await repository.mark_job_failed(
                job_id,
                error=translate(IngestionFailureKind.ACTIVATION_LOST, request_id),
                failure_kind=IngestionFailureKind.ACTIVATION_LOST,
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
            )
    except Exception as exc:  # noqa: BLE001 - every pipeline-stage failure marks the job failed
        # Deliberately `Exception`, not `BaseException`: `asyncio.CancelledError`
        # (raised into this coroutine by the worker when its heartbeat
        # detects a lost lease, §11.2 step 2) must propagate PAST this
        # catch so nothing here writes anything further — "the worker
        # abandons the job without writing anything further" falls out of
        # ordinary cancellation semantics rather than a special case.
        logger.exception(
            "ingestion job %s failed (%s)",
            job_id,
            type(exc).__name__,
            extra={"request_id": request_id},
        )
        await repository.mark_job_failed(
            job_id,
            error=translate(exc, request_id),
            failure_kind=classify(exc),
            actor_user_id=actor_user_id,
            request_id=request_id,
            lease_owner=lease_owner,
        )
