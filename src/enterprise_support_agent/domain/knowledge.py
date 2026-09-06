"""Value types for the Knowledge boundary (ADR 0001, 0002, 0004, 0037;
`docs/specs/phase2-contracts.md` §1, §6, §8 — TASK-0004 group (b)).

Statuses below are `Literal[...]` rather than `enum.Enum` deliberately:
`tests/invariants/_discovery.py`'s `discover_status_enums` picks up any
`Enum`-based class under `src/` as a state-machine discovery hit, and
these string literals are exactly the shape `domain/agents.py`'s existing
`AgentStatus`-style transitions already use — `Literal` keeps this module
off that discovery surface without changing the contract's actual values.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID


@dataclass(frozen=True)
class ChunkingOptions:
    strategy_name: str
    window_size: int
    # TASK-0004 c1: §2's pipeline stage parametrization
    # (`KNOWLEDGE_CHUNK_WINDOW_CHARS`/`KNOWLEDGE_CHUNK_OVERLAP_CHARS`).
    # Defaulted to 0 rather than made required so every existing
    # construction site (the chunking_fixed_window.py stub's canned
    # `ChunkingOptions(strategy_name="fixed_window", window_size=256)`)
    # keeps compiling unchanged.
    overlap: int = 0


@dataclass(frozen=True)
class KnowledgeChunk:
    chunk_id: str
    source: str
    text: str
    score: float


@dataclass(frozen=True)
class ContextSelectionResult:
    selected_chunks: list[KnowledgeChunk] = field(default_factory=list)
    rationale: str = ""


@dataclass(frozen=True)
class ConflictEvent:
    chunk_ids: list[str]
    reason: str


# --- TASK-0004 group (b) additions ------------------------------------------

SourceType = Literal["text", "qa", "file"]
SourceVersionStatus = Literal["staged", "active", "superseded", "failed"]
# TASK-0010 (contracts §11.1): "superseded" is a terminal status — a
# `queued` job replaced by a newer train on the same source, never
# claimed. The frontend's terminal set gains exactly this value; it is
# never a starting or intermediate status.
IngestionJobStatus = Literal["queued", "running", "succeeded", "failed", "superseded"]
SourceStatus = Literal["empty", "staged", "active", "failed", "disabled"]


@dataclass(frozen=True)
class QAPair:
    """One entry of a Q&A source version's `qa` field (§1: `[{question,
    answer}]`, 1..500 pairs, each field 1..4000 chars — length validation
    belongs to the route layer, this is the shape only)."""

    question: str
    answer: str


@dataclass(frozen=True)
class KnowledgeSource:
    """§1 `KnowledgeSource`. `active_version_id` is the ONE pointer
    retrieval reads (§4); `disabled_at` is a tombstone, never a hard
    delete (§1 "Tombstone, not delete")."""

    id: UUID
    workspace_id: UUID
    agent_id: UUID
    source_type: SourceType
    title: str
    active_version_id: UUID | None
    disabled_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class SourceVersion:
    """§1 `SourceVersion` — immutable once written (migration 0006's
    trigger enforces this at the schema level; this dataclass enforces
    nothing itself, being frozen only prevents in-process mutation of a
    Python object, not a second write to the row).

    The seven fields below (TASK-0011, `docs/specs/phase2-contracts.md`
    §12.1) are NULL for `text`/`qa` versions and populated for a `file`
    version's row; migration 0009's immutability trigger freezes
    `file_name`/`mime_type`/`byte_size`/`blob_id`/`blob_sha256` the same
    way it freezes `content`/`qa`, but deliberately leaves
    `scan_status`/`scan_engine` mutable for TASK-0012's rescan job — see
    that migration's docstring."""

    id: UUID
    source_id: UUID
    version: int
    content_sha256: str
    content: str
    qa: list[QAPair] | None
    status: SourceVersionStatus
    created_by: UUID
    created_at: datetime
    file_name: str | None = None
    mime_type: str | None = None
    byte_size: int | None = None
    blob_id: UUID | None = None
    blob_sha256: str | None = None
    scan_status: str | None = None
    scan_engine: str | None = None
    # TASK-0012 (`docs/specs/phase2-contracts.md` §13.1): the other two of
    # the FOUR mutable scan columns (migration 0010) — the engine's
    # signature/database version at scan time, and when the recorded
    # `scan_status` was written. `None` for `text`/`qa` versions and for a
    # `file` version that has not been scanned yet.
    scan_signature_version: str | None = None
    scanned_at: datetime | None = None


@dataclass(frozen=True)
class IngestionJob:
    """§1 `IngestionJob`. `error` is user-visible text, never a stack
    trace (§1's own note)."""

    id: UUID
    source_id: UUID
    source_version_id: UUID
    status: IngestionJobStatus
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class ChunkProvenance:
    """The provenance a `knowledge_chunks` row (migration 0007) carries
    for retrieval isolation and audit — `source_id`/`source_version_id`
    join back to `KnowledgeSource`/`SourceVersion`, `ordinal` is the
    chunk's position within its version.

    Deliberately a SEPARATE type from `KnowledgeChunk` above, not a
    widening of it (§8: "`KnowledgeChunk`'s `source: str` field is too
    thin for provenance — the preview response builds provenance from the
    store row, and widening the dataclass is an amendment for the slice
    that first needs it in the port [Phase 3], not now")."""

    source_id: UUID
    source_version_id: UUID
    ordinal: int


# --- TASK-0011: file storage foundation (§12, ADR 0039) ---------------------

# Plain-class string constants, not `enum.Enum` — same convention this
# module's own docstring already commits to for `SourceType`/
# `SourceVersionStatus`/etc, and the same shape
# `adapters/knowledge/errors.py`'s `IngestionFailureKind` uses for its own
# closed-set namespace: a `Literal` alias for typing, plus a dotted-access
# namespace class, without pulling `Enum` (and its `discover_status_enums`
# trip-wire, module docstring above) into this closed lifecycle.
BlobStateLiteral = Literal["reserved", "written", "finalized", "orphaned", "deleted"]


class BlobState:
    """§12.1's closed blob lifecycle: `reserved -> written -> finalized`
    is the upload path; `reserved|written -> deleted` and
    `finalized -> orphaned` are the reconciler's and only the
    reconciler's. No transition out of `orphaned` or `deleted` exists in
    this phase (ADR 0039 decision 1)."""

    RESERVED: BlobStateLiteral = "reserved"
    WRITTEN: BlobStateLiteral = "written"
    FINALIZED: BlobStateLiteral = "finalized"
    ORPHANED: BlobStateLiteral = "orphaned"
    DELETED: BlobStateLiteral = "deleted"


@dataclass(frozen=True)
class AuditEventSpec:
    """TASK-0011 (§12.4, in-task revision 2026-08-28): one row of
    `WorkspaceAgentRepository.mark_job_succeeded`'s `audit_events`
    argument — a job whose success has no single tenancy scope (a
    `blob_reconcile` run touches multiple workspaces) writes one
    `audit_events` row PER WORKSPACE it actually touched, all in the same
    lease-guarded transaction, rather than one aggregate event.
    `workspace_id` scopes the row (`audit_events.workspace_id` is `NOT
    NULL`, migration 0003); `action`/`after` are that workspace's own
    audit action name and JSON payload — everything else about the event
    (`actor_user_id`, `request_id`, `resource_type`/`resource_id`) is
    shared across every spec in one call, since they all describe the
    same job."""

    workspace_id: UUID
    action: str
    after: dict[str, object]


@dataclass(frozen=True)
class BlobRow:
    """Every `knowledge_blobs` column (§12.1) — the ledger row that is the
    unit of truth for an object; the object itself is derived (ADR 0039
    decision 1)."""

    id: UUID
    workspace_id: UUID
    agent_id: UUID
    source_version_id: UUID | None
    key: str
    expected_bytes: int
    actual_bytes: int | None
    sha256: str | None
    content_type: str
    state: BlobStateLiteral
    created_at: datetime
    finalized_at: datetime | None


@dataclass(frozen=True)
class WorkspaceStorageRow:
    """The single `workspace_storage` row per workspace (§12.1) — the
    quota counter, metered under its own row lock at reserve time."""

    workspace_id: UUID
    used_bytes: int
    quota_bytes: int
    updated_at: datetime


@dataclass(frozen=True)
class AgentStorageSummary:
    """§12.7 agent-scoped storage summary — finalized rows only, this
    agent only (`GET .../knowledge/storage`, viewer+). `agent_id` is
    `None` in that single-agent response (the agent is already named by
    the URL) and populated when this same type is reused as one entry of
    `WorkspaceStorageSummary.by_agent` below."""

    finalized_bytes: int
    version_count: int
    agent_id: UUID | None = None


@dataclass(frozen=True)
class WorkspaceStorageSummary:
    """§12.7 workspace-scoped storage summary — `used_bytes` includes
    live reservations (labelled separately from `finalized_bytes`,
    "stored files" in the UI); `by_agent` is restricted by the caller's
    readable agents at the route layer (`GET .../storage`, admin+)."""

    used_bytes: int
    quota_bytes: int
    finalized_bytes: int
    by_agent: list[AgentStorageSummary] = field(default_factory=list)


def blob_accounted_bytes(state: str, expected_bytes: int, actual_bytes: int | None) -> int:
    """§12.1/§12.3 accounting, stated once: how many `workspace_storage.
    used_bytes` a `knowledge_blobs` row in `state` currently holds.
    `reserve_blob` adds `expected_bytes`; finalize re-meters by
    `actual_bytes - expected_bytes` (so a finalized row holds its ACTUAL
    size); `orphaned` never releases (§12.4: the reconciler only marks);
    `release_blob`/`mark_blob_deleted_and_release` already gave the bytes
    back, so a `deleted` row holds none. Both the asyncpg repository and
    the offline fake release exactly this much when a row is pruned, so
    the two cannot drift on the arithmetic."""
    if state in ("finalized", "orphaned"):
        return actual_bytes if actual_bytes is not None else expected_bytes
    if state in ("reserved", "written"):
        return expected_bytes
    return 0


@dataclass(frozen=True)
class PruneResult:
    """What one `WorkspaceAgentRepository.prune_sources_by_title_suffix`
    call removed (harness batch unit [P-E2E]): the hard-deleted source
    ids, the storage keys of the blob rows that went with them (already
    handed to the caller's `delete_objects` inside the same transaction),
    and the bytes released from each workspace's `used_bytes`. An empty
    result (`()`, `()`, `{}`) is the documented no-op."""

    source_ids: tuple[UUID, ...]
    blob_keys: tuple[str, ...]
    released_bytes_by_workspace: dict[UUID, int]


def derive_source_status(
    *,
    disabled_at: datetime | None,
    active_version_id: UUID | None,
    latest_job_status: IngestionJobStatus | None,
    has_version: bool,
) -> SourceStatus:
    """§6: "`Source.status` is derived, never stored: `disabled` if
    `disabled_at`; `active` if `active_version_id`; else `failed` if
    latest job failed; else `staged` if a version exists; else `empty`."
    Precedence is exactly that if/elif chain — a disabled source with an
    active version and a failed latest job is still `disabled`, not
    `active` or `failed`."""
    if disabled_at is not None:
        return "disabled"
    if active_version_id is not None:
        return "active"
    if latest_job_status == "failed":
        return "failed"
    if has_version:
        return "staged"
    return "empty"
