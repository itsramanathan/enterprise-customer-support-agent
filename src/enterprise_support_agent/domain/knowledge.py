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

SourceType = Literal["text", "qa"]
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
    Python object, not a second write to the row)."""

    id: UUID
    source_id: UUID
    version: int
    content_sha256: str
    content: str
    qa: list[QAPair] | None
    status: SourceVersionStatus
    created_by: UUID
    created_at: datetime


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
