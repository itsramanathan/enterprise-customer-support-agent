"""Read-only access to the workspaces/agents tables the Phase 0
migrations established (§5 tenancy convention). Phase 1 owns the real
lifecycle, RBAC, and `AgentConfigVersion` persistence; this only backs
the three read-only dashboard endpoints the frontend calls today
(`routes/v1.py`). Nothing writes through this module except the
dev-only seed, which talks to the database directly and does not import
it.

Extended (slice 1, spec §3) with membership reads backing
`api/tenancy.py`'s `require_membership` dependency and the
`GET /api/v1/workspaces` endpoint. Still read-only: writes to
`workspace_memberships` are Phase 1's membership-management surface,
which is out of this slice's frozen §6 API.

Extended again (slice 2, spec §4/§6/§7) with the agent lifecycle
mutations and `agent_config_versions` persistence. Every mutating method
here acquires one connection from the pool, runs its SQL and exactly one
`write_audit_event` call inside a single `connection.transaction()`
block, and commits together — "same transaction as the mutation" (spec
§5) means the audit row and the mutation succeed or fail as one unit.

TASK-0004 prerequisite (phase2-contracts.md §9): every method used to
open and close its own `asyncpg`'s per-call `.connect()` per call — correct Phase 0
simplicity (`.harness/learned/skills/add-api-route.md` item 8) until
`publish_draft_config` needed a read-then-write atomic across statements,
which per-call connections structurally can't span. `AsyncpgWorkspaceAgentRepository`
now takes a lifespan-managed `asyncpg.Pool` (see `api/main.py`'s lifespan)
instead of `Settings`; every method acquires from it and releases back in
its `finally`, and `async with connection.transaction():` blocks are
otherwise unchanged — the read-then-write locking this module's docstrings
describe (`publish_draft_config`, `set_agent_status`, `rename_agent`,
`duplicate_agent`) still holds, since it was always about the transaction
span, never about how the connection reached the method.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import asyncpg

from enterprise_support_agent.adapters.governance.audit import write_audit_event
from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureKind, translate
from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize
from enterprise_support_agent.domain.knowledge import (
    AgentStorageSummary,
    AuditEventSpec,
    BlobRow,
    PruneResult,
    WorkspaceStorageSummary,
    blob_accounted_bytes,
)

logger = logging.getLogger("enterprise_support_agent.api.repository")


@dataclass(frozen=True)
class AgentRow:
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    status: str
    created_at: datetime
    updated_at: datetime
    active_version_id: uuid.UUID | None = None
    active_version_number: int | None = None


@dataclass(frozen=True)
class MembershipRow:
    workspace_id: uuid.UUID
    workspace_name: str
    user_id: uuid.UUID
    role: str


@dataclass(frozen=True)
class AgentConfigVersionRow:
    id: uuid.UUID
    agent_id: uuid.UUID
    workspace_id: uuid.UUID
    version_number: int
    instructions: str
    model_id: str
    temperature: float
    guardrails: dict[str, Any]
    status: str
    created_by: uuid.UUID
    created_at: datetime
    published_at: datetime | None


# --- TASK-0004 c1: knowledge slice 1 additions --------------------------
# (docs/specs/phase2-contracts.md §1/§2/§6, ADR 0037)


@dataclass(frozen=True)
class VersionSummary:
    """§6 `Source.active_version`/`Source.latest_version` shape — no
    `content`, unlike `SourceVersionRow` below (§6: "content is NOT
    echoed in lists")."""

    id: uuid.UUID
    version: int
    content_sha256: str
    status: str
    created_at: datetime


@dataclass(frozen=True)
class JobSummary:
    """§6 `Source.latest_job` shape."""

    id: uuid.UUID
    status: str
    error: str | None
    finished_at: datetime | None


@dataclass(frozen=True)
class FileSourceSummary:
    """TASK-0011 (§12.1): `Source.file` shape — `null` for `text`/`qa`
    sources; populated from the LATEST version's file columns plus that
    version's blob's ledger `state` for a `file` source."""

    name: str
    mime_type: str
    byte_size: int
    scan_status: str
    blob_state: str
    # TASK-0012 (§13.1): `null` until a scan has actually run — the LATEST
    # version's `scan_engine`/`scan_signature_version`/`scanned_at`
    # columns, same "populated from the latest version" rule the four
    # fields above already follow.
    scan_engine: str | None = None
    scan_signature_version: str | None = None
    scanned_at: datetime | None = None


@dataclass(frozen=True)
class KnowledgeSourceRow:
    id: uuid.UUID
    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    source_type: str
    title: str
    active_version_id: uuid.UUID | None
    disabled_at: datetime | None
    created_at: datetime
    updated_at: datetime
    active_version: VersionSummary | None = None
    latest_version: VersionSummary | None = None
    latest_job: JobSummary | None = None
    # TASK-0011 (§12.1) — see FileSourceSummary above.
    file: FileSourceSummary | None = None
    # TASK-0015 (§15.1, migration 0011): the crawl settings a URL source
    # was created with (§14.9's shape). `None` for text/qa/file, and
    # migration 0011's ck_knowledge_sources_crawl_config_pairs_with_url
    # makes that pairing a schema fact rather than a convention. Carried
    # on the row every read already returns so the crawl loop reads
    # `seed_urls` off the source it already has instead of re-querying.
    # TASK-0015 never WRITES this from a request — CRUD is TASK-0016's.
    crawl_config: dict[str, Any] | None = None


@dataclass(frozen=True)
class SourceVersionRow:
    """§1 `SourceVersion` — `content`/`qa` here ARE the sanitized values
    (never raw request content, per §1 "Sanitize before persist").

    The seven fields below (TASK-0011, §12.1) are `None` for `text`/`qa`
    versions; defaulted so every pre-existing construction site (the fake
    repository, `test_repository_asyncpg.py`) keeps compiling unchanged."""

    id: uuid.UUID
    source_id: uuid.UUID
    version: int
    content_sha256: str
    content: str
    qa: list[dict[str, str]] | None
    status: str
    created_by: uuid.UUID
    created_at: datetime
    file_name: str | None = None
    mime_type: str | None = None
    byte_size: int | None = None
    blob_id: uuid.UUID | None = None
    blob_sha256: str | None = None
    scan_status: str | None = None
    scan_engine: str | None = None
    # TASK-0012 (§13.1, migration 0010): the other two of the FOUR mutable
    # scan columns of a version — see `domain.knowledge.SourceVersion`'s
    # matching fields for the same docstring.
    scan_signature_version: str | None = None
    scanned_at: datetime | None = None


@dataclass(frozen=True)
class IngestionJobRow:
    id: uuid.UUID
    # NOTE (TASK-0011, `docs/specs/phase2-contracts.md` §12.1): migration
    # 0009 makes the underlying `ingestion_jobs.source_id` column
    # NULLABLE for `kind='blob_reconcile'` rows
    # (`ck_ingestion_jobs_reconcile_source_optional`). This field is
    # deliberately LEFT as `uuid.UUID` (not widened to `| None`) in this
    # task: widening it ripples mypy failures into
    # `adapters/knowledge/ingestion_runner.py`, which is outside this
    # task's scope fence (group (b)'s reconciler work owns that file).
    # A real `blob_reconcile` `ClaimedJob`/`IngestionJobRow` DOES carry
    # `source_id=None` at runtime (Python does not enforce dataclass
    # field types) — `claim_next_job`/`claim_job` already return that
    # correctly (proven by this task's own infra tests). Widen this field
    # to `uuid.UUID | None` in the task that first needs
    # `ingestion_runner.py`/`ingestion_pipeline.py` to dispatch on kind
    # (TASK-0012+), the same way `ClaimedJob.workspace_id`/`agent_id`
    # were widened here.
    source_id: uuid.UUID
    source_version_id: uuid.UUID | None
    status: str
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    # TASK-0010 (contracts §11.1). Required, no default — "no literals for
    # limits" (review fix): a caller that forgot to pass this would
    # otherwise silently fall back to a baked-in literal instead of the
    # Settings-derived value, exactly the class of bug this rule exists to
    # close. Declared here, before the defaulted fields below, so the
    # dataclass's own field-ordering rule (non-default before default)
    # forces every construction site to supply it explicitly.
    max_attempts: int
    # TASK-0010 group (b2) (contracts §11.1, in-task 0008 revision): same
    # "no literal defaults" discipline as `max_attempts` above — a queue
    # is the isolation boundary a live worker's claim predicate relies on
    # (`AND queue = :queue`), so a caller that forgot to pass it would
    # silently fall back to a baked-in literal instead of the
    # Settings-derived `knowledge_job_queue`, exactly the bug this
    # revision exists to close (a live compose worker consumed the infra
    # suite's fixture jobs from the shared database). Required, no
    # default, same reasoning and same field-ordering trick as
    # `max_attempts`.
    queue: str
    # The remaining TASK-0010 columns ARE defaulted: none of them is a
    # "limit" (kind/requested_by/request_id/lease_* are identity/state,
    # not a bound), so the handful of pre-existing construction sites
    # outside this task's fence (a test double, a call site this task
    # doesn't touch) keep compiling unchanged — every real repository row
    # (`_job_row` below) always supplies every one of these explicitly.
    kind: str = "train"
    requested_by: uuid.UUID | None = None
    request_id: str | None = None
    attempt: int = 1
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    heartbeat_at: datetime | None = None
    superseded_by: uuid.UUID | None = None
    failure_kind: str | None = None
    progress: dict[str, Any] = field(default_factory=dict)
    cancel_requested_at: datetime | None = None
    inject_failure: bool = False


@dataclass(frozen=True)
class ClaimedJob:
    """`claim_next_job`/`claim_job`'s return shape (contracts §11.2): every
    `IngestionJobRow` column PLUS the tenancy columns `RETURNING` cannot
    join across (`workspace_id`/`agent_id`, joined from `knowledge_sources`
    in the same claiming statement) — the executor (worker or inline host)
    needs tenancy to call `get_source`/`get_source_version`/
    `activate_version`, none of which `ingestion_jobs` itself carries.

    TASK-0011 (§12.4): `workspace_id`/`agent_id` are `None` for a
    `blob_reconcile` row (`source_id IS NULL`, so there is no
    `knowledge_sources` row to join to) — the claiming statement's join
    becomes a `LEFT JOIN` for exactly this reason. Every OTHER kind
    (`train`/`source_sync`/`agent_sync`) still always names a source, so
    these remain non-`None` in practice for those kinds; the type widens
    to `| None` because the claim path itself cannot distinguish kinds
    before the join runs."""

    job: IngestionJobRow
    workspace_id: uuid.UUID | None
    agent_id: uuid.UUID | None


@dataclass(frozen=True)
class RetrievedChunkRow:
    """§4 retrieval-preview shape's `chunks[]` entries, provenance-first
    (`domain.knowledge.ChunkProvenance`'s justification for why this is a
    SEPARATE type from `domain.knowledge.KnowledgeChunk` applies here
    too: this is a repository row, not the thin `KnowledgeChunk` value
    type `ports/knowledge_engine.py` already uses)."""

    chunk_id: uuid.UUID
    source_id: uuid.UUID
    source_version_id: uuid.UUID
    ordinal: int
    text: str
    distance: float
    # TASK-0015 (§15.5): page provenance, `None` for every non-URL chunk.
    # Defaulted so every pre-existing construction site (the fake
    # repository, `test_repository_asyncpg.py`) keeps compiling unchanged
    # — the same discipline `SourceVersionRow`'s TASK-0011 fields follow.
    # `None` here is what makes §15.5's "the `page` key is ABSENT, not
    # present with null members" expressible in the route: absence and
    # null are different claims on the wire.
    page_canonical_url: str | None = None
    page_version_id: uuid.UUID | None = None
    page_fetched_at: datetime | None = None


# --- TASK-0015: URL snapshot model (§15.1, ADR 0042) --------------------


@dataclass(frozen=True)
class PageRow:
    """§15.1's IDENTITY row. Survives every crawl; `canonical_url`,
    `source_id` and `first_seen_at` are fixed for the life of the page and
    `tombstoned_at` is the only field ever updated after insert — a UI
    hint that, per §15.4, never gates retrieval."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    source_id: uuid.UUID
    canonical_url: str
    first_seen_at: datetime
    tombstoned_at: datetime | None


@dataclass(frozen=True)
class PageVersionRow:
    """§15.2's CONTENT row — immutable in every column (there is no status
    column and therefore no legal-transition half; migration 0011's
    `knowledge_page_versions_guard` is the mechanism). `content` is the
    SANITIZED extracted text, never raw bytes, and `content_sha256` is
    computed over that same sanitized text (§15.3)."""

    id: uuid.UUID
    page_id: uuid.UUID
    fetched_at: datetime
    http_status: int
    content_sha256: str
    content: str
    byte_size: int


@dataclass(frozen=True)
class SourceSyncStateRow:
    """One URL source's schedule and snapshot summary, read after a sync
    and rendered by TASK-0016.

    `page_count` is the number of MEMBERSHIP rows in the source's ACTIVE
    snapshot — the pages currently answerable — not every page the source
    has ever seen. `tombstoned_count` is the number of this source's page
    identities carrying a `tombstoned_at`, i.e. pages observed to have
    gone from the site. The two are independent numbers over different
    tables on purpose: membership is the sole authority on what is
    retrievable (§15.4) and the tombstone flag has no say in it, so a
    reader must be able to see both without inferring one from the
    other."""

    source_id: uuid.UUID
    source_type: str
    active_version_id: uuid.UUID | None
    disabled_at: datetime | None
    schedule_enabled: bool
    schedule_hours: int
    next_sync_at: datetime | None
    last_sync_error: str | None
    consecutive_sync_failures: int
    page_count: int
    tombstoned_count: int


@dataclass(frozen=True)
class AgentSyncEnqueueResult:
    """`enqueue_agent_syncs`'s two-list answer, matching §15.6's response
    body exactly: `enqueued` are `ingestion_jobs.id` values, and
    `already_queued` are `knowledge_sources.id` values that were skipped
    because they already had a `queued`/`running` `source_sync`.

    NOTE (reported to the orchestrator, 2026-08-30): the subtask overview
    froze this method's return as `list[UUID]`. That shape cannot carry
    `already_queued`, which §15.6's contract REQUIRES the route to
    answer, and deriving it in the route with a second query would be a
    TOCTOU against the very partial unique index this method relies on
    for its idempotency. `docs/specs/phase2-contracts.md` §15 wins over
    the brief by the brief's own precedence rule, so the return widened
    here and the difference was reported rather than resolved silently."""

    enqueued: list[uuid.UUID]
    already_queued: list[uuid.UUID]


class SourceNotFoundError(Exception):
    """Raised (not `None`-returned) only by `create_ingestion_job`, whose
    Protocol return type (`IngestionJobRow`, not `| None`) has no `None`
    slot to signal 404 through — every other knowledge method that can
    hit a nonexistent source returns `None` instead (matching
    `get_agent`'s existing shape) and this exception exists purely to
    give this one method an equivalent signal without widening its
    return type. The route (c2, out of scope here) maps this to 404."""


class SourceDisabledError(Exception):
    """§1 "Tombstone, not delete": "A disabled source: rejects edit and
    train with `409 conflict`". Raised by `append_source_version`,
    `update_source_title`, and `create_ingestion_job` when the target
    source's `disabled_at` is set; the route (c2, out of scope here) maps
    this to 409."""


class SourceAlreadyDisabledError(Exception):
    """§1: `DELETE` on an already-disabled source is `409 conflict`
    ("409 if already disabled" — c1 deliverable note)."""


class IngestionJobConflictError(Exception):
    """§6/§11.4: "`conflict` 409 ... train while a job for the same
    source is `running`" (TASK-0010 narrows this from `queued|running` —
    a `queued` job is now superseded instead). Raised by
    `create_ingestion_job`."""


class _LeaseLostDuringActivation(Exception):
    """Internal sentinel, never escapes `activate_version` — raised
    inside its transaction when the guarded job-success write (§11.2)
    matches 0 rows, so asyncpg rolls back every write the transaction
    made (including the CAS pointer flip that already ran), and the
    method's own `except` clause converts this to a plain `False`
    return, identical to the CAS-lost path's own `return False`."""


class StorageQuotaExceededError(Exception):
    """TASK-0011 (§12.3/§12.8): `reserve_blob` refuses, under the
    `workspace_storage` row lock, when `used_bytes + expected_bytes >
    quota_bytes` — no blob row is written. Raised (not `None`-returned),
    same shape as `SourceNotFoundError`/`IngestionJobConflictError`:
    `reserve_blob`'s return type (`BlobRow`, not `| None`) has no `None`
    slot to signal 409 through. No existing generic `ConflictError`
    class exists in this module to reuse (only the five error classes
    above do), so this follows their own one-exception-per-condition
    style rather than widening `IngestionJobConflictError` to a second,
    unrelated meaning. The upload route (group c, out of scope here)
    maps this to `409 storage_quota_exceeded`."""


class BlobNotAvailableError(Exception):
    """TASK-0011 (§12.1/§12.3/§12.5): raised when a blob is not in the
    state a caller needs. `finalize_file_source`/`finalize_file_version`
    raise this when the blob is not `written` at finalize time (the
    `reconcile || finalize` race — ADR 0039 decision 4's "finalize locks
    the blob row ... makes finalize fail closed with blob_not_available,
    the temp object gone"); the download route (group c, out of scope
    here) raises the same class for a non-`finalized` blob. Maps to
    `409 blob_not_available`."""


class DefaultModelIdMissingError(Exception):
    """Raised when a draft/defaults computation needs
    `DEFAULT_AGENT_MODEL_ID` and it is unset (spec §6) — same fail-closed
    discipline as `auth.SessionSecretMissingError`. Never caught by a
    route: it surfaces as the generic 500 `internal_error` envelope,
    since §6's error-code list is frozen and has no dedicated code for a
    misconfigured deployment."""


class WorkspaceAgentRepository(Protocol):
    async def list_agents(
        self, workspace_id: uuid.UUID, *, limit: int | None = None, offset: int | None = None
    ) -> list[AgentRow]: ...

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        """Full row count for `workspace_id`, independent of `limit`/`offset` —
        backs the paginated list response's `total` (spec §6 amendment,
        TASK pagination fix). Kept as a separate method rather than piggy-
        backing a window function onto `list_agents`'s SELECT so the
        no-params byte-identical path (which never needs a count) stays
        exactly the query it always was."""
        ...

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None: ...

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None: ...

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]: ...

    async def create_agent(
        self, workspace_id: uuid.UUID, *, name: str, actor_user_id: uuid.UUID, reason: str | None, request_id: str
    ) -> AgentRow: ...

    async def rename_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow: ...

    async def duplicate_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow: ...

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
        """Persists an already-decided `new_status` (the route validated the
        transition via `domain.agents.apply_transition`/`derive_status`
        before calling this) and writes one audit event with the given
        `action` ('agent.archive' | 'agent.restore').

        `expected_current_status` is the status the route's OWN read saw —
        on a separate, earlier connection, so it can be stale by the time
        this method's transaction acquires the row lock. This method
        re-reads and locks the agent row itself and compares; a mismatch
        (a concurrent mutation landed in between) returns `None` rather
        than blindly overwriting whatever that concurrent mutation wrote
        (agentic_loop review round 3, FIX A). The route surfaces `None`
        as 409."""
        ...

    async def get_draft_config(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID
    ) -> AgentConfigVersionRow | None: ...

    async def get_active_config(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID
    ) -> AgentConfigVersionRow | None:
        """The version production serves — spec §4 (amended 2b887c6):
        this is `active_version_id` gated on the agent actually being
        `published`, not the pointer alone. Archiving leaves the pointer
        in place (restore needs it) but must stop serving it; this method
        is the one place that "archived == out of production" is
        enforced, so every caller (GET .../config today) gets it for
        free."""
        ...

    async def list_config_versions(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID
    ) -> list[AgentConfigVersionRow]: ...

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
    ) -> AgentConfigVersionRow: ...

    async def publish_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow | None:
        """Looks up and publishes the current draft ATOMICALLY, inside its
        own transaction: draft -> published, `published_at` stamped,
        `agents.active_version_id` repointed, `agents.status` set to
        'published' — one transaction, one audit event, even though it
        touches two tables (spec §4).

        Deliberately does NOT take a pre-fetched `draft_id`. An earlier
        version had the route call `get_draft_config` and pass its id
        here on a second connection — a read-then-write pair with a
        window in between where an editor's concurrent PUT could commit,
        so an admin's publish would stamp content they never reviewed
        (agentic_loop review finding). Looking the draft up inside this
        method's own transaction (`SELECT ... FOR UPDATE`) closes that
        window instead of merely narrowing it. Returns `None` when there
        is no draft to publish; the route surfaces 409.

        Also re-reads and locks the AGENT row itself before touching
        anything, for the same reason: the route's own `_require_agent`
        read happened on a separate, earlier connection and can be stale.
        Trusting it would let a concurrently-archived agent be silently
        un-archived and repointed to a new active version — breaking the
        "archived means out of production" invariant `get_active_config`
        establishes (agentic_loop review round 3, FIX A). Returns `None`
        for this case too; the route's 409 message covers both."""
        ...

    # --- TASK-0004 c1: knowledge slice 1 (§1/§2/§6) ----------------------

    async def create_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        source_type: str,
        title: str,
        content: str,
        qa: list[dict[str, str]] | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        crawl_config: dict[str, object] | None = None,
    ) -> KnowledgeSourceRow:
        """Creates the source AND its version-1 row in one transaction
        (§1: a source always has at least one version once created), then
        one audit event `knowledge_source.create`. `content`/`qa` are
        sanitized (`adapters.knowledge.sanitizer.sanitize`) BEFORE
        `content_sha256` is computed or either value is persisted — the
        PII-boundary seam (§1 "Sanitize before persist";
        `tests/invariants/test_knowledge_pii_persistence_boundary.py`).

        TASK-0016 (§16.1): `crawl_config` is written in the SAME INSERT as
        the source row, never by a follow-up UPDATE. Migration 0011's
        `ck_knowledge_sources_crawl_config_pairs_with_url` makes
        `(source_type = 'url') = (crawl_config IS NOT NULL)` a database
        truth, so the intermediate row an insert-then-update would create
        is unrepresentable and the second step never runs — this is a
        constraint, not a style preference. Required for
        `source_type='url'` and refused (by the same constraint) for every
        other type; the route owes the caller a typed 422 first, so the
        constraint is only ever the backstop.

        `schedule_enabled` and `schedule_hours` are written from the SAME
        parsed config in that statement. §14.9 lists both inside
        `crawl_config` while `knowledge/url_crawl.py` (`:596`) reads
        `schedule_hours` off the COLUMN and calls the column the decider;
        writing only the jsonb would let the two disagree, so the UI would
        show one cadence beside another and the scheduler would run a
        third. `next_sync_at` is deliberately NOT written here —
        `record_sync_outcome` is §15.9's single write path for it, and a
        source that has never synced becomes due only after its first
        (manual or bulk) sync."""
        ...

    async def append_source_version(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        content: str,
        qa: list[dict[str, str]] | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> SourceVersionRow | None:
        """`PUT` with new content/qa: appends version N+1 (never updates
        an existing version row — migration 0006's trigger enforces this
        at the schema level too). `FOR UPDATE` on the source row inside
        this method's own transaction (same TOCTOU-closing shape as
        `publish_draft_config`). Raises `SourceDisabledError` if the
        source is disabled (§1: edit on a disabled source is 409).
        Returns `None` if no such source exists in this workspace/agent
        (404)."""
        ...

    async def update_source_title(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        title: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        """Title-only edit — still an audited mutation (§6: "audit
        actions ... `knowledge_source.update` (title-only edits
        included)"). Same disabled/not-found shape as
        `append_source_version`."""
        ...

    async def disable_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        """Tombstone (`disabled_at`), never a hard delete (§1). Raises
        `SourceAlreadyDisabledError` if already disabled (409). Returns
        `None` if not found (404)."""
        ...

    async def enable_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        """TASK-0016 (§16.4). A **conditional** clear, branching on
        whether the source was actually disabled:

        - **was disabled** -> `disabled_at = NULL` **and
          `active_version_id = NULL`**;
        - **already enabled** -> touch nothing at all.

        Both branches return the row and both write
        `knowledge_source.enable`.

        Why the pointer is cleared, when §16.4 also says "leaves
        `active_version_id` alone". `disable_source` sets `disabled_at`
        and touches no pointer, `_SOURCE_SELECT_SQL` joins the active
        version with no `disabled_at` predicate, and
        `derive_source_status` returns `"active"` as soon as `disabled_at`
        clears. So an enable that left the pointer would hand back
        `status="active"` with a populated `active_version` — a source
        answering from a snapshot nobody re-approved, which is EXP-0010's
        class and EXP-0002's shipped instance. That contradicts everything
        else §16.4 says: its own wire comment (`# active_version_id is
        null`), its "comes back with no active version and must be trained
        again", and the §16.8-frozen proof id
        `test_enable_clears_disabled_at_and_leaves_active_version_null`.
        "Leaves alone" forbids **restoring** a pointer — the risk oracle
        names its falsifiers as restore, infer, back-fill — and clearing
        is none of those. Measured, not reasoned: TASK-0016.3's suite
        scores 13/15 with no clear and 15/15 with this one.

        Why the clear is **conditional**. An unconditional clear passes
        the two pointer tests and breaks idempotency: enabling a source
        that was never disabled and is currently serving would take a
        working source offline — the mirror-image availability defect, and
        14/15 on the same suite. §16.4's "no-op" has to mean no writes,
        not "the same writes again".

        **Idempotent**: a second enable must not 409 — a retry after a
        dropped response would read as a failure — and must not succeed
        without auditing, which would lose the record that somebody acted.
        The audit `after` carries the cleared pointer id, so the trail
        answers which version stopped serving and when.

        Returns `None` for an absent or foreign source (404), and takes no
        `now` — `updated_at` comes from SQL `now()`, mirroring
        `disable_source`. That pairing supersedes subtask-overview §4a's
        non-optional return and `now: datetime` parameter (orchestrator
        rulings, 2026-08-30)."""
        ...

    async def update_crawl_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        crawl_config: dict[str, object],
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        """TASK-0016 (§16.2). Writes the `jsonb` column — plus the paired
        `schedule_enabled`/`schedule_hours` columns, for the coherence
        reason `create_source` documents — and the audit event
        `knowledge_source.crawl_config_update`.

        **Creates no version row and touches no `active_version_id`.** The
        edit affects the NEXT sync only and current knowledge stays live.
        Reusing the existing version-bump path here would take the agent's
        current answers offline in order to change a setting that does not
        affect them, which is the highest-severity defect available on
        this surface.

        Same disabled/not-found shape as `append_source_version`: raises
        `SourceDisabledError` for a disabled source (409), returns `None`
        when no such source exists in this workspace/agent (404)."""
        ...

    async def get_source(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> KnowledgeSourceRow | None:
        """§6 `GET .../sources/{sid}` shape: `active_version`,
        `latest_version`, `latest_job` populated on the returned row."""
        ...

    async def list_source_versions(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> list[SourceVersionRow]:
        """Every version of one source, oldest-first — backs §6 `GET
        .../sources/{sid}`'s `versions:[Version]` (the route strips
        `content` from every entry but the latest; that projection is a
        route-layer concern, out of this method's job)."""
        ...

    async def get_source_version(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID, version_id: uuid.UUID
    ) -> SourceVersionRow | None:
        """One version's full row, content included — `InlineIngestionRunner`
        (c1-5) uses this to load the sanitized content it chunks/embeds
        for a specific job's `source_version_id` (which may not be the
        source's LATEST version by the time the job actually runs — §2's
        "edit || train" case)."""
        ...

    async def list_sources(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        limit: int | None = None,
        offset: int | None = None,
        q: str | None = None,
        source_type: str | None = None,
        status: str | None = None,
    ) -> list[KnowledgeSourceRow]:
        """§6.1: "adopts the agents-list amendment verbatim" for the
        no-params/limit/offset shape, EXCEPT ordering — §6.1 restates
        "Order `created_at, id`" as a single ascending order for BOTH the
        unpaginated and paginated paths (unlike `list_agents`, whose
        paginated path is newest-first `DESC`). `offset is None`, not
        `not offset` (EXP-0008: 0 is a legitimate explicit offset).

        TASK-0016 (§16.3) adds three keyword-only filters. `q` matches the
        title OR — for a `url` source — any seed URL in its stored
        `crawl_config`, case-insensitively, as a substring. `status` is
        one of `active|disabled|never_trained`, where `active` EXCLUDES a
        source with no active version (the list-side half of §16.4: a
        source that is not serving must not be listed among those that
        are). `count_sources` takes the SAME three and both build their
        predicate from `_source_filter_sql`, because two hand-written
        WHERE clauses drift and the drift is invisible until a user pages
        past the end of a filtered list."""
        ...

    async def count_sources(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        q: str | None = None,
        source_type: str | None = None,
        status: str | None = None,
    ) -> int:
        """Row count for `(workspace_id, agent_id)` UNDER THE SAME
        PREDICATE `list_sources` applied, independent of `limit`/`offset`
        — backs `list_sources`'s paginated `total`, same shape as
        `count_agents`. A total that ignores a filter the page applied is
        a lying paginator, and it lies in the direction that tells an
        operator there are hundreds of matches when there are four."""
        ...

    async def create_ingestion_job(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        request_id: str,
        actor_user_id: uuid.UUID | None = None,
        max_attempts: int,
        queue: str,
        inject_failure: bool = False,
    ) -> IngestionJobRow:
        """§2/§11.4: `POST .../train` creates an `IngestionJob` for the
        source's LATEST version. `FOR UPDATE` on the source row inside
        this method's own transaction serializes concurrent `train`
        calls on the same source — this is what makes "train||train
        yields exactly one succeeded, one failed" deterministic rather
        than a race the inline runner would have to win (§2's own
        consequence list). Raises `SourceDisabledError` if the source is
        disabled, `IngestionJobConflictError` if a `queued`/`running` job
        already exists for this source (§6: 409, now `running`-only —
        see below). No audit event — job creation is internal ingestion
        state, not one of §6's declared audit actions (those are
        `knowledge.train`/`knowledge.train_failed`, written at
        activation/failure, not at enqueue).

        TASK-0010 (§11.4): a `queued` job for this source is no longer a
        conflict — it is marked `superseded` (`superseded_by` = the new
        job's id) in the SAME transaction that inserts the new `queued`
        row, satisfying the partial unique index's "one open job per
        source" invariant by construction (supersede-then-insert, not
        insert-then-supersede). Only a `running` job still raises
        `IngestionJobConflictError` (it holds a lease and is mid-flight).
        `actor_user_id`/`max_attempts`/`inject_failure` are defaulted so
        callers that predate this amendment keep compiling; the route is
        the one caller that always supplies them explicitly (from the
        request's membership and `Settings.knowledge_job_max_attempts`).

        TASK-0010 group (b2) (§11.1's in-task 0008 revision): `queue` is
        REQUIRED, no default — same "no literal limits" discipline as
        `max_attempts`. The conflict/supersession check above stays
        queue-agnostic ON PURPOSE (checked against ALL open jobs for the
        source, not just this queue's): "one open job per source" is a
        product invariant across every queue, not per-queue isolation —
        only claiming is queue-scoped.

        TASK-0012 (§13.1/§13.5): kind-aware now. `0008`'s partial unique
        index (`ux_ingestion_jobs_one_open_per_source`) has no `kind`
        column in its predicate, so an open `train` row and an open
        `rescan` row on one source are mutually exclusive by
        construction — at most one open row of EITHER kind can ever
        exist. Supersession above still applies only when that one open
        row is itself a `train` row (the "queued -> superseded" flip);
        when it is a `rescan` row instead, this method raises
        `IngestionJobConflictError` the same way a `running` row already
        does — no supersession, no new row (13.5: "Neither kind ever
        supersedes the other")."""
        ...

    async def enqueue_rescan_job(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        source_version_id: uuid.UUID,
        *,
        request_id: str,
        actor_user_id: uuid.UUID | None = None,
        max_attempts: int,
        queue: str,
    ) -> IngestionJobRow:
        """§13.5: `POST …/versions/{vid}/rescan` (group (d), out of this
        task's scope) enqueues a `kind='rescan'` row naming BOTH the
        source and the specific version to rescan — unlike `train`, which
        always targets the source's LATEST version, a rescan targets
        whichever version the caller named (13.1: "a rescan row always
        names its source AND version, like train"). Symmetric with
        `create_ingestion_job`'s own kind-awareness: an open row for this
        source of EITHER kind (`train` or `rescan`) raises
        `IngestionJobConflictError` — never a supersession, never a new
        row, even when the open row is itself a `rescan` (13.5: "409
        while any job is open for the source ... no supersession, no
        row"). Raises `SourceNotFoundError` for a source outside
        `(workspace_id, agent_id)` — the route (group (d)) is responsible
        for the additional 404 cases 13.5 lists (a version outside the
        source, or a non-`file` version); this method only enforces
        tenancy on the source row itself, the same division of labor
        `create_ingestion_job` already has with its own caller."""
        ...

    async def record_parse_result(
        self,
        version_id: uuid.UUID,
        *,
        content: str,
        content_sha256: str,
        job_id: uuid.UUID,
        lease_owner: str,
        now: datetime,
    ) -> bool:
        """§13.2: the ONE-SHOT content write, and the ONLY `UPDATE` of
        `knowledge_source_versions.content` anywhere under `src/` (a
        static invariant pins this — 13.7). One statement, one
        transaction: a lease-guarded compare-and-set matching migration
        0010's trigger allowance exactly — `WHERE id = version_id AND
        content = '' AND status = 'staged' AND blob_id IS NOT NULL AND
        EXISTS (a `running` job row with this `job_id`/`lease_owner`)`.
        `content` here is the SANITIZED extracted text
        (`adapters/knowledge/sanitizer.py`), never raw parser output, and
        `content_sha256` is over that sanitized text (so the chunk
        stage's hash short-circuit compares like with like). Returns
        `True` on exactly one row updated, `False` on zero — the caller
        (13.4's parse stage, out of this task's scope) distinguishes "an
        earlier claimant already parsed this version" (re-read shows
        `content <> ''`) from "this caller's lease was lost" (re-read
        still shows `content == ''`) by reading the row again; this
        method itself makes no such distinction.

        `now` is accepted for the same clock-seam symmetry
        `record_scan_result`'s `scanned_at` parameter gives that method
        (EXP-0013: "jobs ... take `now` as a parameter"), even though
        this write touches no timestamp column — `content`/
        `content_sha256` carry no `updated_at`-shaped column of their
        own, unlike `record_scan_result`'s `scanned_at`."""
        ...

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
    ) -> bool:
        """§13.2's closing sentence: "`record_scan_result` (same guard
        shape, no CAS) writes the four scan columns." Unlike
        `record_parse_result`, there is no compare-and-set on the scan
        columns themselves — migration 0010's trigger leaves
        `scan_status`/`scan_engine`/`scan_signature_version`/`scanned_at`
        outside the frozen-column list entirely (0009's docstring, 13.1),
        so a `rescan` job (13.5) can rewrite all four on an ALREADY-
        scanned version. The only guard is the lease: `WHERE id =
        version_id AND EXISTS (a `running` job row with this
        `job_id`/`lease_owner`)`. `scanned_at` is caller-supplied (the
        injected clock, EXP-0013), not `now()` inside the SQL — the
        caller decides the instant the recorded status was written, same
        discipline as every other clock-coupled write in this module.
        Returns `True` on one row updated, `False` on zero (lost lease)."""
        ...

    async def get_job(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, job_id: uuid.UUID
    ) -> IngestionJobRow | None:
        """§6 `GET .../knowledge/jobs/{job_id}` — scoped through the
        job's source to `(workspace_id, agent_id)`, since `ingestion_jobs`
        has no direct tenancy columns (migration 0006's docstring)."""
        ...

    async def claim_next_job(self, *, lease_owner: str, lease_seconds: int, queue: str) -> ClaimedJob | None:
        """§11.2 step 1, the worker's own claim: one statement,
        `FOR UPDATE SKIP LOCKED LIMIT 1` over the predicate `status =
        'queued' OR (status = 'running' AND lease_expires_at < now())`,
        `ORDER BY created_at` — the oldest claimable row, at-most-one
        claimant per row regardless of how many workers poll
        concurrently. A re-claimed `running` row has its `attempt`
        incremented; a freshly `queued` row does not. If the claimed
        row's incremented `attempt` exceeds `max_attempts`, THIS SAME
        transaction marks it `failed` with `failure_kind='lease_expired'`
        and the translated error (pointer untouched, no further stage
        runs) and the method tries the NEXT claimable row instead of
        returning it — `None` means no claimable, non-exhausted row
        remains, never "the only candidate was exhausted".

        TASK-0010 group (b2): `queue` is REQUIRED (no default) and
        narrows the claim predicate with `AND queue = :queue` — a worker
        never claims a row outside its own configured queue, which is
        the fix for a live worker consuming another consumer's (or a
        test's) fixture jobs from the shared job table."""
        ...

    async def claim_job(
        self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int, queue: str
    ) -> ClaimedJob | None:
        """§11.2 step 1's inline-host variant: the identical guarded
        UPDATE, restricted to `id = job_id` rather than the oldest
        claimable row overall — `InlineIngestionRunner` claims the ONE
        job it just enqueued, with `lease_owner='inline:<request_id>'`,
        so every post-claim write (`activate_version`, `mark_job_failed`)
        is guarded identically on both hosts. Returns `None` if the row
        is not currently claimable (already running under a live lease,
        or terminal) — the caller has no next-row fallback, unlike
        `claim_next_job`. Attempts-exhausted handling is identical to
        `claim_next_job`'s.

        TASK-0010 group (b2): `queue` is REQUIRED (no default) and is
        checked alongside `id = job_id` — an inline host never claims
        across queues either, even by id, same discipline as
        `claim_next_job`."""
        ...

    async def heartbeat_job(self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int) -> bool:
        """§11.2 step 2: renews `heartbeat_at`/`lease_expires_at`, guarded
        by `id = job_id AND lease_owner = lease_owner AND status =
        'running'`. Returns whether the guard matched — `False` means the
        lease was already lost to a recovering claimant, and the caller
        (worker) must abandon the job without writing anything further
        (§11.2's own instruction)."""
        ...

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
    ) -> bool:
        """§2/§11.2 step 4: every pipeline-stage failure marks the job
        `failed` with a user-visible `error` (never a stack trace),
        records `failure_kind`, clears the lease, and leaves
        `active_version_id` untouched. Writes audit action
        `knowledge.train_failed` — the one failure-path audit event §6
        declares. Guarded by `id = job_id AND lease_owner = lease_owner
        AND status = 'running'` (§11.2: "every write in steps 2-4 is
        guarded ... so a worker that lost its lease can never overwrite a
        successor's work") — returns whether it actually wrote, so a
        caller that lost its lease mid-pipeline can tell it wrote
        nothing.

        TASK-0011 (§12.4): a claimed row's `source_id` is `NULL` for
        `kind='blob_reconcile'` (migration 0009's CHECK widening) — there
        is no `knowledge_sources` row to join to and therefore no single
        workspace to scope an audit event to. For such a row this method
        performs the SAME lease-guarded status/error write but SKIPS the
        `knowledge_sources` lookup and the audit event entirely (logged
        at WARNING with the job id, kind, request_id and failure_kind
        instead) — a recorded exception, not an oversight: a
        `blob_reconcile` failure's own success-shaped counterpart
        (`mark_job_succeeded` below) is exactly where per-workspace audit
        events belong; a failed reconcile run touched nothing worth
        auditing per-workspace by definition (it never got as far as
        computing counts).

        TASK-0012 (§13.4): `extra_audit_events`, defaulted to `None` so
        every pre-existing call site keeps compiling unchanged, lets the
        train pipeline's malware-flagged branch write ITS OWN additional
        audit event (`knowledge_source.scan_flagged
        {version_id, scan_engine, scan_signature_version}`) in the SAME
        transaction as `knowledge.train_failed` — one `mark_job_failed`
        call, two audit rows, both under the one lease-guarded UPDATE
        above. Ignored (never read) when `source_id IS NULL`, for the
        same "no workspace to scope an audit event to" reason the
        `blob_reconcile` branch above already skips its own primary
        audit event."""
        ...

    async def mark_job_succeeded(
        self,
        job_id: uuid.UUID,
        *,
        lease_owner: str,
        actor_user_id: uuid.UUID,
        request_id: str,
        audit_events: list[AuditEventSpec],
    ) -> bool:
        """TASK-0011 (§12.4, in-task revision 2026-08-28): the
        lease-guarded job-success write for a kind that has no
        domain-specific combined write of its own (`activate_version`
        remains the ONLY success path for `train`; this method exists
        because `blob_reconcile` has nothing analogous to "activate a
        version" to piggyback the job-success write onto). One
        transaction: the guarded `UPDATE ingestion_jobs SET status =
        'succeeded', finished_at = now(), lease_owner = NULL,
        lease_expires_at = NULL, heartbeat_at = NULL WHERE id = job_id
        AND lease_owner = lease_owner AND status = 'running'` — 0 rows
        means the lease was already lost to a recovering claimant, and
        this method returns `False` having written NOTHING further (no
        audit event either); 1 row means the write landed, and in the
        SAME transaction, one `audit_events` row is written per entry in
        `audit_events` (`AuditEventSpec.workspace_id`/`action`/`after`),
        all sharing this call's `actor_user_id`/`request_id` and
        `resource_type='ingestion_job'`/`resource_id=job_id`. An empty
        `audit_events` list is valid (a run that touched nothing still
        succeeds the job, just writes zero audit rows) — the job-success
        write and "how many audit rows, if any" are independent."""
        ...

    async def stage_chunks(
        self,
        source_version_id: uuid.UUID,
        chunks: list[tuple[int, str, list[float]]],
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> None:
        """Bulk-inserts `(ordinal, text, embedding)` triples as
        `knowledge_chunks` rows with `status` implicitly 'staged' — §2:
        "stage chunks (status stays 'staged')". No audit event: chunks
        are derived, machine-generated content, not an independently
        auditable mutation; their provenance IS the audit trail
        (`knowledge.train`'s before/after pointers cover the version they
        belong to). TASK-0010: `ON CONFLICT (source_version_id, ordinal)
        DO NOTHING` makes a re-run after a partial stage (a crash mid-
        `executemany`) converge to the identical chunk set rather than
        raising a unique-violation on the ordinals that already landed
        (§11.2 step 3: "a re-run after a partial stage yields the
        identical chunk set").

        TASK-0015: this method takes NO advisory lock, unlike
        `stage_page_chunks` and `copy_chunks_by_reference`, and that is
        deliberate rather than an oversight. This is the TRAIN path: the
        caller supplies the ordinals, one train job owns its source
        version outright, and a train never interleaves with the page
        copies of a URL crawl — the two write disjoint source versions of
        disjoint source types. The lock exists on the URL pair because
        THEY derive their ordinals from the snapshot's current maximum
        and genuinely race each other; adding it here would serialise the
        train path against nothing."""
        ...

    async def copy_chunks(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        from_version_id: uuid.UUID,
        to_version_id: uuid.UUID,
    ) -> None:
        """ADR 0003 rule 2's hash short-circuit (§2: identical
        `content_sha256` as the currently-active version skips
        re-embedding) is "skip re-embedding", never "serve nothing" —
        `InlineIngestionRunner` calls this instead of `stage_chunks` when
        the short-circuit fires, so the newly-activated version has its
        own `knowledge_chunks` rows (retrieval, §4, joins on
        `source_version_id = active_version_id`; a version with zero
        chunk rows serves nothing regardless of what its predecessor
        had). One `INSERT ... SELECT` statement, not a read followed by
        a separate write — `tests/invariants/
        test_read_then_write_atomicity.py`'s static resolver only flags
        two SEPARATE SQL calls against the same table in one
        transaction; a single INSERT whose source is a SELECT is one
        call, and copying rows nobody is concurrently mutating (a prior
        version's already-staged/active chunks are never touched by any
        other write path) needs no lock for this to be correct.
        TASK-0010: `ON CONFLICT (source_version_id, ordinal) DO NOTHING`
        makes this idempotent too, by the same key the short-circuit
        already copies through."""
        ...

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
    ) -> bool:
        """§2's compare-and-set, EXACTLY: one transaction, the literal
        CAS `UPDATE ... WHERE id = :source_id AND workspace_id = :ws AND
        disabled_at IS NULL AND active_version_id IS NOT DISTINCT FROM
        :expected_previous`. 0 rows -> returns `False`, nothing else in
        this method runs (the caller, `InlineIngestionRunner`/the worker,
        is responsible for calling `mark_job_failed` with
        'activation lost'). 1 row -> in the SAME transaction: the job's
        success write is ALSO guarded (`id = job_id AND lease_owner =
        lease_owner AND status = 'running'`, TASK-0010 §11.2's "every
        write in steps 2-4 is guarded"); if that guard matches 0 rows
        (this caller's lease was lost to a recovering claimant since it
        started), the WHOLE transaction rolls back and this method
        returns `False` too — the CAS pointer flip and the version-status
        writes are undone, not left half-applied. Only when BOTH the CAS
        and the guarded job write succeed does this transaction commit:
        previous version (if any) -> 'superseded', new version ->
        'active', job -> 'succeeded', audit `knowledge.train` with
        `before`/`after` = previous/new `active_version_id`. The single
        write site for `active_version_id` is unchanged — `job_id`/
        `lease_owner` only gate the job-success write alongside it."""
        ...

    async def enqueue_due_source_syncs(
        self, *, now: datetime, max_attempts: int, queue: str, requested_by: uuid.UUID
    ) -> int:
        """§11.4: `python -m enterprise_support_agent.knowledge.sync_due`'s
        one statement — `INSERT ... SELECT ... FROM knowledge_sources
        WHERE schedule_enabled AND next_sync_at <= :now AND disabled_at
        IS NULL AND source_type = 'url' ON CONFLICT (source_id) WHERE
        status IN ('queued', 'running') DO NOTHING`, keyed on the same partial unique index
        `create_ingestion_job` supersedes through. Every inserted row is
        `kind='source_sync'`, `status='queued'`, `source_version_id
        NULL` — this method imports no stage code and never executes
        anything. Returns the number of rows actually inserted.

        TASK-0015 (§15.7) adds the `source_type = 'url'` predicate. It was
        missing, so a `file` source with a `next_sync_at` in the past was
        being enqueued for a crawl it can never have. "Files are never
        re-synced" is a MUST and this predicate is the mechanism that
        enforces it — not a convention and not a caller-side filter;
        `rescan` (§13.5) remains the only scheduled file job.

        `queue`/`requested_by` are both REQUIRED (no default), same "no
        literal limits/identity" discipline as `max_attempts`:
        `queue` is the configured queue this enqueuer writes into
        (§11.3's `KNOWLEDGE_JOB_QUEUE`); `requested_by` is the seeded
        SYSTEM user (`api/seed.py`'s `SYSTEM_USER_ID`) — §11.1's "System
        actor for scheduler-enqueued rows": `audit_events.actor_user_id`
        stays `NOT NULL`, so a scheduler-enqueued row now always carries
        a real (if privilege-less) actor rather than `NULL`, and
        `adapters/knowledge/ingestion_pipeline.py`'s actor-null refusal
        becomes unreachable by construction for rows this method
        inserts."""
        ...

    async def retrieve(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, embedding: list[float], *, limit: int
    ) -> list[RetrievedChunkRow]:
        """§4's retrieval-preview query, side-effect free: joins
        `knowledge_chunks.source_version_id =
        knowledge_sources.active_version_id`, `disabled_at IS NULL`,
        scoped to `(workspace_id, agent_id)`, ordered by cosine distance
        ascending. No rows written, no audit event.

        TASK-0015 (§15.4) adds page provenance and the active-snapshot
        membership test. A chunk is admitted when
        `page_version_id IS NULL` (text, Q&A and file chunks have no page)
        OR its page version is a member of the source's active snapshot.
        The `IS NULL` arm is not optional: omitting it silently removes
        every non-URL source from retrieval."""
        ...

    # --- TASK-0015: URL snapshot model (§15.1-§15.4, §15.9, ADR 0042) ----

    async def upsert_page(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        canonical_url: str,
        now: datetime,
    ) -> PageRow:
        """§15.1's identity row, idempotent on `(source_id,
        canonical_url)`. Two crawl workers racing on the same URL must
        produce one row and no error, so this is a single
        `INSERT ... ON CONFLICT ... DO UPDATE ... RETURNING`, never a
        check-then-insert (that shape is a TOCTOU and is a recorded defect
        class in this repository). `first_seen_at` is written on insert
        and never touched again — `now` is an explicit parameter
        (EXP-0013), never read from the clock here."""
        ...

    async def get_active_page_version(
        self, source_id: uuid.UUID, *, canonical_url: str
    ) -> PageVersionRow | None:
        """The page version that is a member of the source's ACTIVE
        snapshot, or `None` when the page is new, was not carried into the
        active snapshot, or the source has no active version yet. This is
        what the crawl compares `content_sha256` against to decide reuse
        (§15.3). Returns `None` rather than raising: "this page has no
        active version" is an ordinary crawl outcome, not an error."""
        ...

    async def insert_page_version(
        self,
        page_id: uuid.UUID,
        *,
        fetched_at: datetime,
        http_status: int,
        content_sha256: str,
        content: str,
        byte_size: int,
    ) -> PageVersionRow: ...

    async def add_snapshot_member(
        self, source_version_id: uuid.UUID, page_version_id: uuid.UUID, *, ordinal: int
    ) -> None:
        """Membership row. A REUSED page version gets a membership row and
        NO new content row — that is the whole of §15.3's differential
        reuse mechanism, and the same page version being a member of many
        snapshots is exactly what migration 0011's composite primary key
        is drawn to allow (while forbidding it twice in ONE snapshot)."""
        ...

    async def copy_chunks_by_reference(
        self, source_version_id: uuid.UUID, page_version_id: uuid.UUID
    ) -> int:
        """Insert chunk rows for `source_version_id` that carry the SAME
        `page_version_id` and the same text and embedding as the rows the
        source's currently-active snapshot already holds for that page.
        Returns the number of rows inserted so the caller can assert reuse
        actually happened.

        One `INSERT ... SELECT`: the text and the vector are copied inside
        the database, never round-tripped through Python and never passed
        through `_vector_literal` (which would re-serialise and could lose
        precision). No embedding provider is constructed — §15.3's
        guarantee is not "the same numbers" but "the same rows", because
        re-embedding unchanged text yields DIFFERENT vectors the moment
        the provider, model or model version changes.

        Tenancy is structural rather than parameterised: the statement
        resolves the owning source from `source_version_id` itself and
        copies only rows already belonging to that source, so a crafted
        `page_version_id` from another tenant selects nothing.

        SAFE TO CALL CONCURRENTLY for many pages of one snapshot. Copies
        into the same target snapshot are serialised inside this method by
        a transaction-scoped advisory lock keyed on that snapshot; the
        caller does not have to (and must not need to) know that
        `knowledge_chunks`'s `UNIQUE (source_version_id, ordinal)` makes
        the ordinal assignment a read-then-write."""
        ...

    async def record_sync_outcome(
        self,
        source_id: uuid.UUID,
        *,
        now: datetime,
        ok: bool,
        error: str | None,
        schedule_hours: int,
    ) -> None:
        """§15.9's SINGLE write path for `next_sync_at`,
        `last_sync_error` and `consecutive_sync_failures`, and the only
        place the backoff arithmetic exists — neither the worker nor the
        route computes it, so the two cannot disagree.

        Failure `n` schedules `now + [1h, 4h, 24h][min(n, 3) - 1]`: 1st
        failure +1 h, 2nd +4 h, 3rd AND EVERY FAILURE AFTER +24 h. Success
        resets the counter to 0, clears `last_sync_error` and schedules
        `now + schedule_hours`. `error` is a TRANSLATED code from
        `adapters/knowledge/errors.py`, never `str(exc)`
        (`tests/invariants/test_job_errors_are_translated.py` enforces
        that statically). `now` is an explicit parameter (EXP-0013)."""
        ...

    async def enqueue_agent_syncs(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        max_attempts: int,
        queue: str,
        requested_by: uuid.UUID,
        request_id: str,
    ) -> AgentSyncEnqueueResult:
        """§15.6's fan-out: one `queued` `source_sync` row per eligible URL
        source of this agent, enqueue-only — nothing is executed here.

        Eligible is `source_type = 'url' AND disabled_at IS NULL`, scoped
        to BOTH `workspace_id` and `agent_id`. `schedule_enabled` is
        deliberately NOT part of it: that column gates §15.7's scheduled
        sweep, and an admin asking for a sync by hand must still get one
        on a source whose nightly schedule is off.

        Idempotency is structural, not a check-then-insert: `0008`'s
        partial unique index `ux_ingestion_jobs_one_open_per_source`
        allows one open row per source, so a source that already has a
        `queued`/`running` job is skipped by `ON CONFLICT DO NOTHING` and
        reported in `already_queued` (§15.6). Two admins posting
        simultaneously therefore cannot double-enqueue. A DIRECT duplicate
        enqueue of one named source while another is running remains
        `409` under §11's supersession rule, which this method does not
        touch.

        Writes exactly ONE `knowledge_source.sync_requested` audit event, in the
        SAME transaction as the fan-out (the repo-wide "audit row and
        mutation succeed or fail as one unit" rule). It targets the
        AGENT, not any one source: the admin asked to sync an agent, and
        one row per enqueued job would make the number of audit rows a
        function of how many sources happened to be eligible. `after`
        carries `{enqueued_count, already_queued_count}` — counts, not
        ids, since the ids are already in the response and in
        `ingestion_jobs`."""
        ...

    async def get_source_sync_state(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> SourceSyncStateRow | None:
        """Sync schedule + active-snapshot summary for one source, or
        `None` when the source is not visible to `(workspace_id,
        agent_id)` — the tenancy `None` every other read here returns, so
        a foreign source is indistinguishable from an absent one.

        See `SourceSyncStateRow` for what `page_count` and
        `tombstoned_count` each count and why they are separate."""
        ...

    async def tombstone_pages_absent_from(
        self, source_id: uuid.UUID, source_version_id: uuid.UUID, *, now: datetime
    ) -> int:
        """Set `tombstoned_at` on every page of this source that has no
        membership row in `source_version_id`, and CLEAR it on every page
        that does (a page that came back is no longer gone). Returns the
        number newly tombstoned.

        This writes a UI HINT and nothing else. §15.4 is explicit that
        membership is the sole authority on retrievability and that no
        query in the retrieval path may read `tombstoned_at`; a page
        disappears from answers the moment the new snapshot activates
        without it, whether or not this method has run. It exists because
        §15.1 gives `knowledge_pages` a `tombstoned_at` column that
        nothing else in the repository surface ever writes, which would
        leave it permanently `NULL` and the count it feeds permanently
        zero.

        Idempotent: the return is how many were NEWLY tombstoned, so a
        retried sync reports 0 rather than double-counting."""
        ...

    async def record_job_progress(
        self, job_id: uuid.UUID, *, progress: dict[str, Any], lease_owner: str
    ) -> bool:
        """Write `ingestion_jobs.progress` for a RUNNING job held by
        `lease_owner`, returning whether the write landed.

        Lease-guarded on exactly the predicate `heartbeat_job` uses
        (`id`, `lease_owner`, `status = 'running'`) and for the same
        reason: a worker whose lease expired and was re-claimed elsewhere
        must not be able to overwrite the new owner's progress with its
        own stale view of a crawl it is no longer running. `False` is an
        ordinary outcome — the caller has lost the lease and should stop
        — not an error."""
        ...

    async def stage_page_chunks(
        self,
        source_version_id: uuid.UUID,
        page_version_id: uuid.UUID,
        chunks: list[tuple[str, list[float]]],
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> int:
        """Stage freshly-embedded chunks for ONE page of a URL snapshot,
        each carrying `page_version_id`. Returns the number inserted.

        Unlike `stage_chunks`, the caller does NOT supply ordinals: they
        are assigned here, contiguously, appended after the target
        snapshot's current maximum. A crawl chunks many pages
        independently and has no way to know what ordinal range another
        page is about to take, so a caller-numbered API would either
        force the crawl to serialise or collide on
        `UNIQUE (source_version_id, ordinal)`.

        SAFE TO CALL CONCURRENTLY, and concurrently with
        `copy_chunks_by_reference` — both take the same snapshot-keyed
        advisory lock, which is what a real crawl needs: a sync stages the
        changed pages and copies the unchanged ones into the same
        snapshot at the same time."""
        ...

    # --- TASK-0011: file storage foundation (§12, ADR 0039) --------------

    async def reserve_blob(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, *, expected_bytes: int, content_type: str, quota_bytes: int
    ) -> BlobRow:
        """§12.3 step 2: one transaction — `INSERT ... workspace_storage
        ON CONFLICT DO NOTHING` (creates the row with `quota_bytes` on
        first use), `SELECT ... FOR UPDATE` on that row, refuse
        `StorageQuotaExceededError` when `used_bytes + expected_bytes >
        quota_bytes` (no blob row is written), else INSERT the blob row
        `reserved` with a UUID-derived key (`<uuid[:2]>/<uuid>`, never
        user text) and `used_bytes += expected_bytes`. Two concurrent
        reserves on one workspace serialise on the row lock and cannot
        both pass (§12.3/§12.9). `quota_bytes` is REQUIRED, no default —
        the same "no literal limits" discipline `max_attempts`/`queue`
        already follow: a caller that forgot to pass it would silently
        fall back to a baked-in literal instead of
        `Settings.knowledge_storage_quota_bytes`."""
        ...

    async def mark_blob_written(self, blob_id: uuid.UUID, *, actual_bytes: int, sha256: str) -> BlobRow:
        """§12.3 step 4: `reserved -> written`, `actual_bytes`/`sha256`
        recorded — no transaction needed (single-row UPDATE), no other
        table touched. Raises `BlobNotAvailableError` if the row is not
        currently `reserved`."""
        ...

    async def release_blob(
        self,
        blob_id: uuid.UUID,
        *,
        reason_kind: str,
        byte_size: int,
        mime_declared: str,
        actor_user_id: uuid.UUID,
        request_id: str,
    ) -> None:
        """§12.3 step 6 "release" path (any refusal after reserve): one
        transaction — the blob row (locked `FOR UPDATE`) -> `deleted`,
        `workspace_storage.used_bytes -= expected_bytes`, and the audit
        event `knowledge_source.upload_refused` with EXACTLY
        `{reason_kind, byte_size, mime_declared}` — never the filename or
        any content (§12.3's own closing sentence). Deleting the temp
        object itself is the CALLER's job (group c/the blob-store
        adapter); this method only ever touches Postgres rows."""
        ...

    async def finalize_file_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        blob_id: uuid.UUID,
        title: str,
        file_name: str,
        mime_type: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        rename: Callable[[], Awaitable[None]],
    ) -> KnowledgeSourceRow:
        """§12.3 step 6 "finalize" path, POST shape: creates the source
        (`source_type='file'`) AND its version-1 row in the SAME
        transaction `create_source` already uses for text/qa, plus the
        blob-specific work §12.1/§12.3 add: the version's `content` is
        `''` (its `content_sha256` the hash of that empty string) and
        `status='staged'`, `scan_status='pending'`, `scan_engine=NULL`
        until TASK-0012 feeds real processing in; the blob row (locked
        `FOR UPDATE`, checked `written`) -> `finalized` with
        `source_version_id`/`finalized_at`; `used_bytes` adjusted by
        `actual_bytes - expected_bytes`; one audit event
        `knowledge_source.upload` with sanitized metadata only. `rename`
        is invoked INSIDE this transaction, immediately before commit
        (§12.1/§12.3: "the rename to the final key and the state flip to
        finalized are one finalize transaction"); if it raises, the whole
        transaction rolls back and nothing is written — the caller (group
        b/c) passes the blob-store rename, tests pass a stub. Raises
        `BlobNotAvailableError` (no writes at all) if the blob is not
        `written` (the `reconcile || finalize` race, ADR 0039 decision
        4)."""
        ...

    async def finalize_file_version(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        blob_id: uuid.UUID,
        file_name: str,
        mime_type: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        rename: Callable[[], Awaitable[None]],
    ) -> SourceVersionRow | None:
        """§12.3 step 6 "finalize" path, PUT shape: the same transaction
        as `finalize_file_source` above, but appends version N+1 under
        the EXISTING source (`FOR UPDATE` on the source row, same
        TOCTOU-closing shape as `append_source_version`) instead of
        creating a new source. Returns `None` if no such source exists in
        this workspace/agent (404, matching `append_source_version`'s own
        shape). Raises `BlobNotAvailableError` under the identical
        condition `finalize_file_source` does."""
        ...

    async def get_blob(self, workspace_id: uuid.UUID, agent_id: uuid.UUID, blob_id: uuid.UUID) -> BlobRow | None:
        """A single blob row scoped to `(workspace_id, agent_id)` —
        backs the download route's state check (group c, out of scope
        here) and is used directly by this task's own tests."""
        ...

    async def begin_download(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        version_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        request_id: str,
    ) -> tuple[SourceVersionRow, BlobRow]:
        """§12.5's download-audit transaction (group (c) fence extension,
        2026-08-29): resolves the version scoped to
        `(workspace_id, agent_id, source_id)` (raises
        `SourceNotFoundError` if it does not exist there — the route maps
        this to the identical 404 an unknown agent returns), reads that
        version's blob row `FOR SHARE`, raises `BlobNotAvailableError`
        unless the blob's state is `finalized`, and writes the audit
        event `knowledge_source.download` (`after={version_id,
        byte_size}`) — all inside ONE transaction, before returning
        either row to the caller. The route (group c) streams the
        response only after this returns successfully; a missing object
        after this state check is the route's own 404, not this method's
        concern."""
        ...

    async def agent_storage_summary(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentStorageSummary:
        """§12.7 agent scope: `finalized_bytes`/`version_count` summed
        over `finalized` `knowledge_blobs` rows only for this
        `(workspace_id, agent_id)` — reserved/written/orphaned/deleted
        rows never count as "stored files" (§12.7's own distinction).
        Read-only, no audit event."""
        ...

    async def workspace_storage_summary(
        self, workspace_id: uuid.UUID, *, readable_agent_ids: list[uuid.UUID]
    ) -> WorkspaceStorageSummary:
        """§12.7 workspace scope: `used_bytes`/`quota_bytes` from the
        `workspace_storage` row (a workspace with no reservation yet has
        no row — `used_bytes=0, quota_bytes=0` rather than a missing-row
        error, since a read-only summary must never conjure a write just
        to materialize a row `reserve_blob` would otherwise create on
        first use); `finalized_bytes` summed over every
        `finalized` blob in the workspace; `by_agent` restricted to
        `readable_agent_ids` (the route's caller-visible-agents filter —
        `readable_agent_ids` is REQUIRED, no default, same "no literal
        scope" discipline as `queue`/`quota_bytes` above: a caller that
        forgot to pass it would silently see every agent in the
        workspace, not just the ones it can read). Read-only, no audit
        event."""
        ...

    async def enqueue_blob_reconcile(
        self, *, requested_by: uuid.UUID, queue: str, max_attempts: int, workspace_id: uuid.UUID | None
    ) -> uuid.UUID | None:
        """§12.4: `INSERT ... ingestion_jobs (kind='blob_reconcile',
        source_id=NULL, status='queued', queue=queue, requested_by=
        requested_by) ON CONFLICT DO NOTHING` under
        `ux_ingestion_jobs_one_open_reconcile` — a targetless conflict
        clause (the index is a partial expression index; matching a
        conflict target to it is finicky, targetless catches the
        violation the same way `create_ingestion_job`'s sibling paths
        rely on `ON CONFLICT ... DO NOTHING` elsewhere in this module).
        Returns the new job's id, or `None` when one is already open —
        never raises for that case (this is an idempotent no-op enqueue,
        not a conflict the caller needs to handle). `requested_by`/
        `queue`/`max_attempts` are all REQUIRED, no default, same "no
        literal identity/limits" discipline as `enqueue_due_source_syncs`
        above.

        `workspace_id` is also REQUIRED, no default (TASK-0011 (g) fix,
        EXP-0012 class): the row's `source_id` is always NULL for this
        kind (§12.1's CHECK), so there is no `knowledge_sources` join a
        claiming worker could otherwise use to learn a scope from —
        without this parameter, a job carries no record of which
        workspace (if any) it was meant to be bounded to, and
        `run_claimed_job`'s dispatch (`ingestion_pipeline.py`) always
        swept every workspace when it ran the job, regardless of what the
        DIRECT `run_blob_reconcile(workspace_id=...)` caller intended.
        Persisted as `progress = {"workspace_id": "<uuid>"}` when given,
        `{}` when `None` (a genuine every-workspace sweep — the compose
        scheduler's own production enqueue) — `progress` already exists
        on this table and is read generically elsewhere, so this reuses
        it rather than adding a dedicated column for one kind's one
        field. The claiming dispatch reads it back off
        `ClaimedJob.job.progress.get("workspace_id")`."""
        ...

    async def list_stale_unfinalized_blobs(
        self, *, older_than_seconds: int, limit: int, now: datetime, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]:
        """§12.4 reconciler stage 1's candidate set: every `reserved` or
        `written` row with `created_at < now - older_than_seconds`,
        oldest first, capped at `limit`. Read-only — the reconciler locks
        and re-checks each row itself (`mark_blob_deleted_and_release`
        below) before acting, since age can change between this read and
        that write.

        `now` is REQUIRED, no default (TASK-0011 (c) fix, 2026-08-29,
        EXP-0012 class): the caller (the worker/pipeline host) passes
        real wall-clock time; a test passes a synthetic `now` computed
        from a FRESH row's own `created_at` + the orphan age it wants to
        simulate, rather than backdating `created_at` itself. Backdating
        a fixture row made it indistinguishable from a genuinely stale
        row to any OTHER process reading real wall-clock time against the
        same table — including a live compose reconciler worker sharing
        the dev database, which would race the test's own row and
        legitimately reconcile it out from under the test. Threading an
        explicit `now` through this method (rather than the SQL's own
        `now()`) closes that class: a fixture's row is never actually old
        by any clock but the one the test itself supplies.

        `workspace_id` is also REQUIRED, no default (TASK-0011 (g) fix,
        EXP-0012 class): `None` returns candidates across every
        workspace (the production pipeline dispatch's own case — a
        reconcile job genuinely spans workspaces), a concrete id restricts
        the candidate set to just that workspace. Closes the same class
        of bug the `now` fix above closes: a scan-every-workspace run
        driven by a test's own local, throwaway `BlobStore` has no way to
        see another workspace's REAL objects, so without this filter it
        would treat a genuine row it merely can't corroborate as stale/
        orphaned — destructive and cross-tenant, purely from sharing a
        database with other tests or real traffic."""
        ...

    async def list_finalized_blobs(
        self, *, limit: int, after_id: uuid.UUID | None, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]:
        """§12.4 reconciler stage 2's candidate set: every `finalized`
        row, keyset-paginated by `id > after_id` (never offset — the
        reconciler may run over more rows than fit one page), ordered by
        `id`, capped at `limit`. Read-only; `stat()`-ing the object to
        decide `orphaned` is the CALLER's job (the blob-store adapter),
        this method only enumerates candidates.

        `workspace_id` is REQUIRED, no default, same discipline and same
        TASK-0011 (g) fix rationale as `list_stale_unfinalized_blobs`
        above: `None` means every workspace, a concrete id scopes the
        candidate set to just that workspace so a reconcile run bounded
        to one workspace can never mark another workspace's genuinely
        present-but-unverifiable-by-this-store object `orphaned`."""
        ...

    async def mark_blob_deleted_and_release(self, blob_id: uuid.UUID) -> bool:
        """§12.4 reconciler stage 1: one transaction — locks the blob row
        `FOR UPDATE`, RE-CHECKS `state IN ('reserved', 'written')` (age is
        the caller's job via `list_stale_unfinalized_blobs`; this method
        re-verifies state only, since a blob can transition between that
        read and this write — e.g. a concurrent finalize), and if still
        eligible: `state='deleted'`, `workspace_storage.used_bytes -=
        expected_bytes`. Idempotent: a row already `deleted` (or no
        longer `reserved`/`written`) matches nothing and this returns
        `False` — the caller (the reconciler, which already deleted the
        filesystem objects before calling this) treats `False` as "already
        handled", never an error. Returns whether it actually
        transitioned the row."""
        ...

    async def mark_blob_orphaned(self, blob_id: uuid.UUID) -> bool:
        """§12.4 reconciler stage 2: locks the blob row `FOR UPDATE`,
        re-checks `state = 'finalized'`, and if so sets `state='orphaned'`.
        Never touches `workspace_storage` (§12.1: "the reconciler never
        deletes a finalized object; it only marks a missing one
        orphaned" — the bytes this row accounted for are not released,
        since the row itself is not deleted). Idempotent the same way
        `mark_blob_deleted_and_release` is: a row no longer `finalized`
        matches nothing and this returns `False`."""
        ...

    # ------------------------------------------------------------------
    # TASK-0016.3 (§16.5, orchestrator ruling 2026-08-30). APPENDED, not
    # interleaved: this method is added by the bulk subtask under a
    # widened owned-paths carve-out while another subtask edits the rest
    # of this file, so it sits at the very end of the Protocol and at the
    # very end of the asyncpg class rather than beside its relatives.
    # ------------------------------------------------------------------

    async def enqueue_bulk_train(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        max_attempts: int,
        queue: str,
    ) -> IngestionJobRow:
        """One source's share of `POST .../knowledge/sources:bulk` with
        `action: "train"` — the SAME enqueue `create_ingestion_job`
        performs, plus ONE `knowledge_source.train_requested` audit event
        in the SAME transaction.

        **Why this is not a flag on `create_ingestion_job`.** §16.5 wants
        one audit event per affected source for every bulk action, and
        `create_ingestion_job` deliberately writes none — job creation is
        internal ingestion state, not one of §6's declared audit actions,
        and `POST .../sources/{sid}/train` accordingly audits two hops
        deep at activation (`tests/invariants/
        test_mutating_routes_audited.py`'s `_KNOWN_UNAUDITED_BY_DESIGN`
        records exactly that). Adding an enqueue-time event there would
        silently change the single-source route's audit behaviour to buy
        bulk its own, so bulk gets its own method and that route is left
        untouched. `enqueue_agent_syncs` +
        `knowledge_source.sync_requested` is the standing precedent for
        an enqueue-time audit written inside the repository transaction.

        **The event is written for a QUEUED source only.** Every refusal
        below raises before the audit write, so a source reported
        `skipped` or `not_found` leaves no event behind — an audit row
        for an action that never happened is worse than no row at all,
        because nothing downstream can tell the two apart.

        Refusals are `create_ingestion_job`'s own three, unchanged, so the
        caller needs no new vocabulary: `SourceNotFoundError` (absent, or
        in another agent — indistinguishable), `SourceDisabledError`, and
        `IngestionJobConflictError` for a `running` job of any kind or an
        open job of a kind other than `train`. §11.4's
        supersede-then-insert is likewise inherited: an open QUEUED
        `train` row is superseded rather than refused, so the source ends
        with exactly one open train job — which is what the caller asked
        for."""
        ...

    # ------------------------------------------------------------------
    # Harness batch unit [P-E2E]. APPENDED at the end of the Protocol (and
    # of the asyncpg class / the offline fake), TASK-0016.3's precedent.
    # ------------------------------------------------------------------

    async def prune_sources_by_title_suffix(
        self,
        *,
        title_suffix: str,
        workspace_id: uuid.UUID | None,
        delete_objects: Callable[[Sequence[str]], Awaitable[None]],
    ) -> PruneResult:
        """MAINTENANCE hard delete of every knowledge source whose title
        ends with `title_suffix` — the one deliberate exception to §1's
        "tombstone, never a hard delete", which is a rule about the
        PRODUCT's DELETE route (still a tombstone). This exists for rows
        no user owns: what an e2e run created under the seeded Demo Agent
        (`e2e file upload <RUN_ID>`, ...) and would otherwise leave behind
        forever (`enterprise_support_agent.maintenance.prune_e2e`, the
        only caller). Never reachable from a route.

        One transaction: locks the matching `knowledge_sources` rows `FOR
        UPDATE`, then the blob rows their versions reference (either
        direction of the `knowledge_source_versions.blob_id <->
        knowledge_blobs.source_version_id` cycle) `FOR UPDATE`; breaks the
        cycle by nulling `knowledge_blobs.source_version_id` (both FKs are
        NO ACTION, neither DEFERRABLE, and the versions guard trigger
        fires on UPDATE only — no DDL); `DELETE`s the sources so the
        cascade takes versions/jobs/chunks/pages/members; `DELETE`s the
        blob rows; releases from each workspace's `used_bytes` exactly
        what those rows held (`domain.knowledge.blob_accounted_bytes`);
        and invokes `delete_objects(keys)` INSIDE the transaction
        immediately before commit — `finalize_file_source`'s `rename`
        shape: if object deletion raises, every ledger write above rolls
        back and a re-run still finds the rows by title. Lock order
        `knowledge_sources` -> `knowledge_blobs` -> `workspace_storage`,
        the same order `finalize_file_version` takes.

        `workspace_id` is REQUIRED, no default (EXP-0012 class): `None`
        is an explicit every-workspace sweep, a concrete id scopes the
        predicate to that workspace. A blank `title_suffix` matches every
        title and is refused with `ValueError` before any connection is
        acquired. No match: nothing is written, `delete_objects` is not
        called, and the empty `PruneResult` is returned."""
        ...


_AGENT_SELECT_SQL = """
    SELECT a.id, a.workspace_id, a.name, a.status, a.created_at, a.updated_at,
           a.active_version_id, v.version_number AS active_version_number
    FROM agents a
    LEFT JOIN agent_config_versions v ON v.id = a.active_version_id
"""


# Suffixes, not whole statements, and PURE LITERALS rather than constants built
# from `_AGENT_SELECT_SQL`. `tests/invariants/test_read_then_write_atomicity.py`
# resolves module constants with an EMPTY constant table
# (`_module_string_constants` passes `{}` into `_resolve_sql_expr`), so a
# constant defined in terms of another constant resolves to None and is not
# registered — the call site then reads as unresolvable and the invariant fails
# closed. Concatenating `constant + constant` at the call site IS resolvable,
# because that resolution runs with the table populated.

# The unpaginated list: exactly the clause this route has always issued —
# oldest-first, no window. This is the byte-identical path (spec §6.1).
_AGENT_LIST_CLAUSE = " WHERE a.workspace_id = $1 ORDER BY a.created_at, a.id"

# The paginated window: NEWEST-first, so page 1 holds what someone most recently
# created. `a.id` tie-breaks — `created_at` alone is not unique enough to page
# against, and two agents created in the same instant could otherwise be
# reordered between the page-1 and page-2 queries, dropping or repeating a row.
# `LIMIT NULL` means "no limit" and `OFFSET 0` means "from the start" in
# Postgres, so an offset-only request still works through this statement.
_AGENT_PAGE_CLAUSE = (
    " WHERE a.workspace_id = $1 ORDER BY a.created_at DESC, a.id DESC LIMIT $2 OFFSET $3"
)

_CONFIG_VERSION_COLUMNS = """
    id, agent_id, workspace_id, version_number, instructions, model_id, temperature,
    guardrails, status, created_by, created_at, published_at
"""

# --- TASK-0004 c1: knowledge slice 1 SQL (§1/§2/§4/§6) -------------------
# Same module-literal-or-`+`-concatenation discipline as the agent SQL
# above (comment on _AGENT_LIST_CLAUSE explains why: the read-then-write
# atomicity invariant's static resolver only follows those shapes).

# One query for a source PLUS its active-version summary, latest-version
# summary (via a LATERAL subquery on `version DESC`), and latest-job
# summary (via a LATERAL subquery on `created_at DESC`) — the "in one
# query or few" §6 asks for, done as one. Reused for both a single-source
# GET and the list/paginated surface by appending a different suffix
# clause below, same pattern as _AGENT_SELECT_SQL + _AGENT_LIST_CLAUSE.
_SOURCE_SELECT_SQL = """
    SELECT s.id, s.workspace_id, s.agent_id, s.source_type, s.title, s.active_version_id,
           s.disabled_at, s.created_at, s.updated_at, s.crawl_config,
           av.id AS av_id, av.version AS av_version, av.content_sha256 AS av_sha,
           av.status AS av_status, av.created_at AS av_created_at,
           lv.id AS lv_id, lv.version AS lv_version, lv.content_sha256 AS lv_sha,
           lv.status AS lv_status, lv.created_at AS lv_created_at,
           lv.file_name AS lv_file_name, lv.mime_type AS lv_mime_type, lv.byte_size AS lv_byte_size,
           lv.scan_status AS lv_scan_status, lvb.state AS lvb_state,
           lv.scan_engine AS lv_scan_engine, lv.scan_signature_version AS lv_scan_signature_version,
           lv.scanned_at AS lv_scanned_at,
           lj.id AS lj_id, lj.status AS lj_status, lj.error AS lj_error, lj.finished_at AS lj_finished_at
    FROM knowledge_sources s
    LEFT JOIN knowledge_source_versions av ON av.id = s.active_version_id
    LEFT JOIN LATERAL (
        SELECT v.id, v.version, v.content_sha256, v.status, v.created_at,
               v.file_name, v.mime_type, v.byte_size, v.scan_status, v.blob_id,
               v.scan_engine, v.scan_signature_version, v.scanned_at
        FROM knowledge_source_versions v
        WHERE v.source_id = s.id
        ORDER BY v.version DESC
        LIMIT 1
    ) lv ON true
    LEFT JOIN knowledge_blobs lvb ON lvb.id = lv.blob_id
    LEFT JOIN LATERAL (
        SELECT j.id, j.status, j.error, j.finished_at
        FROM ingestion_jobs j
        WHERE j.source_id = s.id
        ORDER BY j.created_at DESC
        LIMIT 1
    ) lj ON true
"""

_SOURCE_GET_CLAUSE = " WHERE s.workspace_id = $1 AND s.agent_id = $2 AND s.id = $3"

# §6.1: "Order `created_at, id`" — ONE ascending order for both the
# unpaginated and paginated paths (unlike list_agents, whose paginated
# path is newest-first DESC; §6.1 restates the order explicitly rather
# than leaving "verbatim" to import that asymmetry).
_SOURCE_LIST_CLAUSE = " WHERE s.workspace_id = $1 AND s.agent_id = $2 ORDER BY s.created_at, s.id"
_SOURCE_PAGE_CLAUSE = (
    " WHERE s.workspace_id = $1 AND s.agent_id = $2 ORDER BY s.created_at, s.id LIMIT $3 OFFSET $4"
)

# TASK-0016 (§16.3): the closed vocabularies the route validates against
# and this module trusts. Both are also asserted at the route (a value
# outside them is a 422, never a silently ignored filter), so reaching
# here with something else is a programming error, not a request.
SOURCE_TYPES: tuple[str, ...] = ("text", "qa", "file", "url")
SOURCE_STATUS_FILTERS: tuple[str, ...] = ("active", "disabled", "never_trained")

# The `?q=` bound (§16.3). A longer query is refused at the route, never
# truncated — a silently truncated search returns results for a query the
# operator did not type. Lives here beside the predicate that consumes it.
SOURCE_Q_MAX_CHARS = 200


def _schedule_columns_from(crawl_config: dict[str, object] | None) -> tuple[bool, int]:
    """The `(schedule_enabled, schedule_hours)` COLUMN values that pair
    with a stored `crawl_config` (TASK-0016, §16.1/§16.2).

    §14.9 puts both inside `crawl_config`, while `knowledge/url_crawl.py`
    (`:596`) reads `schedule_hours` off the column and records that the
    column is what §15.7's due set and §15.9's backoff operate on — so the
    column decides. Writing only the jsonb would let a source display one
    cadence and be scheduled on another. Derived in ONE place so the
    create and update paths cannot drift.

    A non-integer `schedule_hours` cannot reach here from a request
    (`parse_crawl_config` refuses anything but 24 or 168); the fallback
    exists for a value written before that validation existed and is the
    column's own DDL default."""
    if not crawl_config:
        return False, 24
    hours = crawl_config.get("schedule_hours", 24)
    return (
        bool(crawl_config.get("schedule_enabled")),
        hours if isinstance(hours, int) and not isinstance(hours, bool) else 24,
    )


def _like_escape(value: str) -> str:
    """Escape LIKE's own metacharacters so a `%` a user typed searches for
    a literal `%`. Backslash first, or it would escape the escapes this
    function is about to add."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _source_filter_sql(
    *,
    q: str | None,
    source_type: str | None,
    status: str | None,
    next_index: int,
) -> tuple[str, list[object]]:
    """The ONE predicate `list_sources` and `count_sources` both append
    after `s.workspace_id = $1 AND s.agent_id = $2`.

    Returns `(sql_fragment, params)`, where the fragment's placeholders
    start at `$next_index`. Written once and shared rather than repeated
    per call site: two separately hand-written WHERE clauses drift, and a
    page and a total under different predicates is the lying-paginator
    defect §16.3 names — invisible until someone pages past the end of a
    filtered list.
    """
    fragments: list[str] = []
    params: list[object] = []
    index = next_index

    if source_type is not None:
        fragments.append(f" AND s.source_type = ${index}")
        params.append(source_type)
        index += 1

    if status == "active":
        # EXCLUDES a source with no active version — §16.4's list-side
        # half. A never-trained source is not serving and must not appear
        # among those that are (EXP-0010).
        fragments.append(" AND s.disabled_at IS NULL AND s.active_version_id IS NOT NULL")
    elif status == "disabled":
        fragments.append(" AND s.disabled_at IS NOT NULL")
    elif status == "never_trained":
        fragments.append(" AND s.disabled_at IS NULL AND s.active_version_id IS NULL")

    if q is not None:
        # Title OR any seed URL of a url source. The seed URLs stored in
        # `crawl_config` are the CANONICAL forms TASK-0016 writes, which
        # is what makes a substring the operator remembers from the
        # address bar find the source (§16.1's "store the canonical form").
        fragments.append(
            f"""
            AND (
                s.title ILIKE ${index} ESCAPE '\\'
                OR (
                    s.source_type = 'url'
                    AND EXISTS (
                        SELECT 1
                        FROM jsonb_array_elements_text(
                            COALESCE(s.crawl_config -> 'seed_urls', '[]'::jsonb)
                        ) AS seed(url)
                        WHERE seed.url ILIKE ${index} ESCAPE '\\'
                    )
                )
            )"""
        )
        params.append(f"%{_like_escape(q)}%")
        index += 1

    return "".join(fragments), params

_VERSION_COLUMNS = (
    "id, source_id, version, content_sha256, content, qa, status, created_by, created_at, "
    "file_name, mime_type, byte_size, blob_id, blob_sha256, scan_status, scan_engine, "
    "scan_signature_version, scanned_at"
)

# TASK-0011 (§12.1): knowledge_blobs' full column list, one place, reused by
# every method that reads a blob row (get_blob, reserve/mark_blob_written,
# list_stale_unfinalized_blobs, list_finalized_blobs) — same discipline as
# _JOB_COLUMNS/_VERSION_COLUMNS above.
_BLOB_COLUMNS = (
    "id, workspace_id, agent_id, source_version_id, key, expected_bytes, actual_bytes, sha256, "
    "content_type, state, created_at, finalized_at"
)

_JOB_COLUMNS = (
    "id, source_id, source_version_id, status, error, started_at, finished_at, created_at, "
    "kind, requested_by, request_id, attempt, max_attempts, queue, lease_owner, lease_expires_at, "
    "heartbeat_at, superseded_by, failure_kind, progress, cancel_requested_at, inject_failure"
)

# §2's compare-and-set, verbatim.
_ACTIVATE_VERSION_CAS_SQL = """
    UPDATE knowledge_sources
       SET active_version_id = $1, updated_at = now()
     WHERE id = $2 AND workspace_id = $3
       AND disabled_at IS NULL
       AND active_version_id IS NOT DISTINCT FROM $4
    RETURNING id
"""


def _vector_literal(values: list[float]) -> str:
    """pgvector's text input format (`[v1,v2,...]`) — there is no
    `pgvector` Python package in this project's dependencies (spiked
    against live Postgres before writing this), so embeddings cross
    asyncpg as this string, cast with `::vector` at the SQL call site,
    and are parsed back the same way on read (`_parse_vector` below)."""
    return "[" + ",".join(repr(v) for v in values) + "]"


def _parse_vector(text: str) -> list[float]:
    """Inverse of `_vector_literal` — asyncpg hands back a `vector`
    column as its Postgres text representation (`"[v1,v2,...]"`) with no
    registered codec."""
    return [float(v) for v in text.strip("[]").split(",")]


def _version_summary(record: asyncpg.Record, prefix: str) -> "VersionSummary | None":
    if record[f"{prefix}_id"] is None:
        return None
    return VersionSummary(
        id=record[f"{prefix}_id"],
        version=record[f"{prefix}_version"],
        content_sha256=record[f"{prefix}_sha"],
        status=record[f"{prefix}_status"],
        created_at=record[f"{prefix}_created_at"],
    )


def _job_summary(record: asyncpg.Record) -> "JobSummary | None":
    if record["lj_id"] is None:
        return None
    return JobSummary(
        id=record["lj_id"],
        status=record["lj_status"],
        error=record["lj_error"],
        finished_at=record["lj_finished_at"],
    )


def _file_summary(record: asyncpg.Record) -> FileSourceSummary | None:
    """TASK-0011 (§12.1): `null` unless the LATEST version actually
    carries file columns (a `text`/`qa` source, or a `file` source with
    no version yet, both leave `lv_file_name` NULL)."""
    if record["source_type"] != "file" or record["lv_file_name"] is None:
        return None
    return FileSourceSummary(
        name=record["lv_file_name"],
        mime_type=record["lv_mime_type"],
        byte_size=record["lv_byte_size"],
        scan_status=record["lv_scan_status"],
        blob_state=record["lvb_state"],
        scan_engine=record["lv_scan_engine"],
        scan_signature_version=record["lv_scan_signature_version"],
        scanned_at=record["lv_scanned_at"],
    )


def _json_object(value: object) -> dict[str, Any] | None:
    """asyncpg hands a `jsonb` column back as `str` unless a codec is
    registered, and this repository registers none — so decode at the row
    boundary rather than leaving callers to guess which they got."""
    if value is None:
        return None
    if isinstance(value, str):
        decoded = json.loads(value)
        return decoded if isinstance(decoded, dict) else None
    return value if isinstance(value, dict) else None


def _source_row(record: asyncpg.Record) -> KnowledgeSourceRow:
    return KnowledgeSourceRow(
        id=record["id"],
        workspace_id=record["workspace_id"],
        agent_id=record["agent_id"],
        source_type=record["source_type"],
        title=record["title"],
        active_version_id=record["active_version_id"],
        disabled_at=record["disabled_at"],
        created_at=record["created_at"],
        updated_at=record["updated_at"],
        active_version=_version_summary(record, "av"),
        latest_version=_version_summary(record, "lv"),
        latest_job=_job_summary(record),
        file=_file_summary(record),
        crawl_config=_json_object(record["crawl_config"]),
    )


def _version_row(record: asyncpg.Record) -> SourceVersionRow:
    qa = record["qa"]
    if isinstance(qa, str):
        qa = json.loads(qa)
    return SourceVersionRow(
        id=record["id"],
        source_id=record["source_id"],
        version=record["version"],
        content_sha256=record["content_sha256"],
        content=record["content"],
        qa=qa,
        status=record["status"],
        created_by=record["created_by"],
        created_at=record["created_at"],
        file_name=record["file_name"],
        mime_type=record["mime_type"],
        byte_size=record["byte_size"],
        blob_id=record["blob_id"],
        blob_sha256=record["blob_sha256"],
        scan_status=record["scan_status"],
        scan_engine=record["scan_engine"],
        scan_signature_version=record["scan_signature_version"],
        scanned_at=record["scanned_at"],
    )


def _page_row(record: asyncpg.Record) -> PageRow:
    return PageRow(
        id=record["id"],
        workspace_id=record["workspace_id"],
        agent_id=record["agent_id"],
        source_id=record["source_id"],
        canonical_url=record["canonical_url"],
        first_seen_at=record["first_seen_at"],
        tombstoned_at=record["tombstoned_at"],
    )


def _page_version_row(record: asyncpg.Record) -> PageVersionRow:
    return PageVersionRow(
        id=record["id"],
        page_id=record["page_id"],
        fetched_at=record["fetched_at"],
        http_status=record["http_status"],
        content_sha256=record["content_sha256"],
        content=record["content"],
        byte_size=record["byte_size"],
    )


def _blob_row(record: asyncpg.Record) -> BlobRow:
    return BlobRow(
        id=record["id"],
        workspace_id=record["workspace_id"],
        agent_id=record["agent_id"],
        source_version_id=record["source_version_id"],
        key=record["key"],
        expected_bytes=record["expected_bytes"],
        actual_bytes=record["actual_bytes"],
        sha256=record["sha256"],
        content_type=record["content_type"],
        state=record["state"],
        created_at=record["created_at"],
        finalized_at=record["finalized_at"],
    )


def _job_row(record: asyncpg.Record) -> IngestionJobRow:
    progress = record["progress"]
    if isinstance(progress, str):
        progress = json.loads(progress)
    return IngestionJobRow(
        id=record["id"],
        source_id=record["source_id"],
        source_version_id=record["source_version_id"],
        status=record["status"],
        error=record["error"],
        started_at=record["started_at"],
        finished_at=record["finished_at"],
        created_at=record["created_at"],
        kind=record["kind"],
        requested_by=record["requested_by"],
        request_id=record["request_id"],
        attempt=record["attempt"],
        max_attempts=record["max_attempts"],
        queue=record["queue"],
        lease_owner=record["lease_owner"],
        lease_expires_at=record["lease_expires_at"],
        heartbeat_at=record["heartbeat_at"],
        superseded_by=record["superseded_by"],
        failure_kind=record["failure_kind"],
        progress=progress,
        cancel_requested_at=record["cancel_requested_at"],
        inject_failure=record["inject_failure"],
    )


def _claimed_job_row(record: asyncpg.Record) -> ClaimedJob:
    """Same shape as `_job_row`, plus the `workspace_id`/`agent_id` the
    claiming statement's join adds — used only by `claim_next_job`/
    `claim_job`, whose `RETURNING`-plus-join query yields both the job
    columns and the tenancy columns in a single record."""
    return ClaimedJob(job=_job_row(record), workspace_id=record["workspace_id"], agent_id=record["agent_id"])


def _config_row(record: asyncpg.Record) -> AgentConfigVersionRow:
    guardrails = record["guardrails"]
    if isinstance(guardrails, str):
        guardrails = json.loads(guardrails)
    return AgentConfigVersionRow(
        id=record["id"],
        agent_id=record["agent_id"],
        workspace_id=record["workspace_id"],
        version_number=record["version_number"],
        instructions=record["instructions"],
        model_id=record["model_id"],
        temperature=float(record["temperature"]),
        guardrails=guardrails,
        status=record["status"],
        created_by=record["created_by"],
        created_at=record["created_at"],
        published_at=record["published_at"],
    )


@dataclass
class AsyncpgWorkspaceAgentRepository:
    # Lifespan-managed pool (created in main.py's app lifespan; a short-lived
    # pool for scripts/tests, per api/seed.py and tests/api/conftest.py's
    # `infra_repository`). Every method acquires from it and releases back
    # rather than opening/closing its own connection per call (TASK-0004
    # prerequisite; the 13 asyncpg per-call .connect() call sites this class used
    # to have generated a real publish TOCTOU once atomicity required a
    # transaction spanning more than one statement — see the module
    # docstring and .harness/learned/skills/add-api-route.md's item 8).
    pool: asyncpg.Pool

    async def list_agents(
        self, workspace_id: uuid.UUID, *, limit: int | None = None, offset: int | None = None
    ) -> list[AgentRow]:
        """Two statements, deliberately, and they order differently.

        Unpaginated is the statement this route always had — oldest-first,
        unchanged, which is what keeps the no-params response byte-identical
        for every caller that exists today (spec §6.1).

        Paginated orders NEWEST-first. Oldest-first plus a page window puts a
        just-created agent on the LAST page, invisible on the page the
        dashboard lands on — a regression pagination itself introduced, since
        before it every row rendered and the newest was always on screen. It
        broke 8 of 12 browser specs and leaked a row per failure. Page 1 =
        newest makes "the newest agent is reachable" true by construction
        instead of by luck (DEC-0005-F).

        The asymmetry is real and documented in §6.1 rather than left to be
        discovered. It is available only because nothing paginated before this
        change, so the paginated surface's order was still ours to define.

        Both statements are module-level literals rather than one string built
        through control flow: `tests/invariants/test_read_then_write_atomicity.py`'s
        static SQL resolver follows literal/module-constant/`+`/f-string shapes
        only, so a conditional expression inside `fetch(...)` would make this
        call site uncertifiable — and would hand three parameters to a
        one-parameter statement.
        """
        connection = await self.pool.acquire()
        try:
            # `offset is None`, NOT `not offset`: 0 is falsy, so `not offset`
            # reads an explicit `offset=0` as "no pagination requested" and
            # serves the whole table. The route rejects offset-without-limit
            # before reaching here, and this branch matches that definition of
            # "truly unpaginated" rather than a looser one.
            if limit is None and offset is None:
                rows = await connection.fetch(
                    _AGENT_SELECT_SQL + _AGENT_LIST_CLAUSE, workspace_id
                )
            else:
                rows = await connection.fetch(
                    _AGENT_SELECT_SQL + _AGENT_PAGE_CLAUSE, workspace_id, limit, offset or 0
                )
            return [AgentRow(**row) for row in rows]
        finally:
            await self.pool.release(connection)

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        connection = await self.pool.acquire()
        try:
            total = await connection.fetchval(
                "SELECT COUNT(*) FROM agents WHERE workspace_id = $1", workspace_id
            )
            return int(total)
        finally:
            await self.pool.release(connection)

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2",
                workspace_id,
                agent_id,
            )
            return AgentRow(**row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def create_agent(
        self, workspace_id: uuid.UUID, *, name: str, actor_user_id: uuid.UUID, reason: str | None, request_id: str
    ) -> AgentRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                agent_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO agents (id, workspace_id, name, status) VALUES ($1, $2, $3, 'draft')",
                    agent_id,
                    workspace_id,
                    name,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, agent_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent.create",
                    resource_type="agent",
                    resource_id=agent_id,
                    request_id=request_id,
                    reason=reason,
                    after={"name": name, "status": "draft"},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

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
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # FOR UPDATE (agentic_loop review round 3, FIX A): rename
                # has no invariant a stale read could violate the way
                # publish/archive do, but the class fix is "read the row
                # you're about to mutate inside your own transaction, and
                # lock it" — applied here too rather than leaving this as
                # the next place the same pattern goes missing.
                before = await connection.fetchrow(
                    "SELECT name FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE", workspace_id, agent_id
                )
                await connection.execute(
                    "UPDATE agents SET name = $1, updated_at = now() WHERE workspace_id = $2 AND id = $3",
                    name,
                    workspace_id,
                    agent_id,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, agent_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent.rename",
                    resource_type="agent",
                    resource_id=agent_id,
                    request_id=request_id,
                    reason=reason,
                    before={"name": before["name"]} if before is not None else None,
                    after={"name": name},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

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
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # FOR UPDATE (I4, docs/harness-redesign-plan.md AMENDMENT
                # 1 — same class as "agentic_loop review round 3, FIX A"
                # elsewhere in this class): reads the source row and then
                # INSERTs a copy built from it, so an unlocked read lets a
                # concurrent rename land in between and the duplicate
                # copies a name nobody ever committed to see duplicated.
                original = await connection.fetchrow(
                    "SELECT name FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE", workspace_id, agent_id
                )
                new_id = uuid.uuid4()
                new_name = name or f"{original['name']} (copy)" if original is not None else name or "Untitled (copy)"
                await connection.execute(
                    "INSERT INTO agents (id, workspace_id, name, status) VALUES ($1, $2, $3, 'draft')",
                    new_id,
                    workspace_id,
                    new_name,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, new_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent.duplicate",
                    resource_type="agent",
                    resource_id=new_id,
                    request_id=request_id,
                    reason=reason,
                    before={"source_agent_id": str(agent_id)},
                    after={"name": new_name},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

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
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # Lock and re-read the agent row fresh (agentic_loop
                # review round 3, FIX A) rather than trusting the status
                # the route saw on an earlier, separate connection.
                current = await connection.fetchrow(
                    "SELECT status FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                if current is None or current["status"] != expected_current_status:
                    return None
                await connection.execute(
                    "UPDATE agents SET status = $1, updated_at = now() WHERE workspace_id = $2 AND id = $3",
                    new_status,
                    workspace_id,
                    agent_id,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, agent_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action=action,
                    resource_type="agent",
                    resource_id=agent_id,
                    request_id=request_id,
                    reason=reason,
                    before={"status": expected_current_status},
                    after={"status": new_status},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

    async def get_draft_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                f"SELECT {_CONFIG_VERSION_COLUMNS} FROM agent_config_versions "
                "WHERE workspace_id = $1 AND agent_id = $2 AND status = 'draft'",
                workspace_id,
                agent_id,
            )
            return _config_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def get_active_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                f"""
                SELECT {", ".join(f"v.{c.strip()}" for c in _CONFIG_VERSION_COLUMNS.split(","))}
                FROM agents a
                JOIN agent_config_versions v ON v.id = a.active_version_id
                WHERE a.workspace_id = $1 AND a.id = $2 AND a.status = 'published'
                """,
                workspace_id,
                agent_id,
            )
            return _config_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def list_config_versions(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> list[AgentConfigVersionRow]:
        connection = await self.pool.acquire()
        try:
            rows = await connection.fetch(
                f"SELECT {_CONFIG_VERSION_COLUMNS} FROM agent_config_versions "
                "WHERE workspace_id = $1 AND agent_id = $2 ORDER BY version_number",
                workspace_id,
                agent_id,
            )
            return [_config_row(r) for r in rows]
        finally:
            await self.pool.release(connection)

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
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                existing = await connection.fetchrow(
                    "SELECT id, instructions, model_id, temperature, guardrails FROM agent_config_versions "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND status = 'draft' FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                guardrails_json = json.dumps(guardrails)
                if existing is not None:
                    existing_guardrails = existing["guardrails"]
                    if isinstance(existing_guardrails, str):
                        # asyncpg returns jsonb as a raw string with no
                        # custom codec registered, same as `_config_row`
                        # already accounts for on read. Skipping this
                        # here (agentic_loop review finding) meant the
                        # audit `before` snapshot passed the string
                        # straight to write_audit_event, which then
                        # json.dumps()d an already-JSON string —
                        # `before.guardrails` came out double-encoded
                        # while `after.guardrails` was a plain object.
                        existing_guardrails = json.loads(existing_guardrails)
                    before: dict[str, Any] | None = {
                        "instructions": existing["instructions"],
                        "model_id": existing["model_id"],
                        "temperature": float(existing["temperature"]),
                        "guardrails": existing_guardrails,
                    }
                    row = await connection.fetchrow(
                        f"""
                        UPDATE agent_config_versions
                        SET instructions = $1, model_id = $2, temperature = $3, guardrails = $4::jsonb
                        WHERE id = $5
                        RETURNING {_CONFIG_VERSION_COLUMNS}
                        """,
                        instructions,
                        model_id,
                        temperature,
                        guardrails_json,
                        existing["id"],
                    )
                else:
                    before = None
                    next_version = await connection.fetchval(
                        "SELECT COALESCE(MAX(version_number), 0) + 1 FROM agent_config_versions "
                        "WHERE workspace_id = $1 AND agent_id = $2",
                        workspace_id,
                        agent_id,
                    )
                    new_id = uuid.uuid4()
                    row = await connection.fetchrow(
                        f"""
                        INSERT INTO agent_config_versions
                            (id, agent_id, workspace_id, version_number, instructions, model_id, temperature,
                             guardrails, status, created_by)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, 'draft', $9)
                        RETURNING {_CONFIG_VERSION_COLUMNS}
                        """,
                        new_id,
                        agent_id,
                        workspace_id,
                        next_version,
                        instructions,
                        model_id,
                        temperature,
                        guardrails_json,
                        actor_user_id,
                    )
                assert row is not None
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent_config.draft_update",
                    resource_type="agent_config_version",
                    resource_id=row["id"],
                    request_id=request_id,
                    reason=reason,
                    before=before,
                    after={
                        "instructions": instructions,
                        "model_id": model_id,
                        "temperature": temperature,
                        "guardrails": guardrails,
                    },
                )
            return _config_row(row)
        finally:
            await self.pool.release(connection)

    async def publish_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # Lock and re-read the AGENT row fresh, first — before
                # touching the draft at all (agentic_loop review round 3,
                # FIX A). The route's own agent read happened on a
                # separate, earlier connection: trusting it would let a
                # concurrently-archived agent be silently un-archived and
                # repointed to a new active version by the UPDATE below.
                agent_row = await connection.fetchrow(
                    "SELECT status FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                if agent_row is None or agent_row["status"] == "archived":
                    return None

                # Look the draft up and lock it inside THIS transaction
                # rather than accepting a pre-fetched id from the caller
                # (agentic_loop review finding — see the Protocol
                # docstring): that closes the race where an editor's
                # concurrent PUT lands between a separate read and write.
                draft = await connection.fetchrow(
                    "SELECT id FROM agent_config_versions "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND status = 'draft' FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                if draft is None:
                    return None
                draft_id = draft["id"]
                row = await connection.fetchrow(
                    f"""
                    UPDATE agent_config_versions SET status = 'published', published_at = now()
                    WHERE id = $1 AND status = 'draft'
                    RETURNING {_CONFIG_VERSION_COLUMNS}
                    """,
                    draft_id,
                )
                if row is None:
                    # Belt-and-suspenders: the row lock above should make
                    # this unreachable, but a failed guard here is "no
                    # draft to publish", never a 500 from an unmet assert.
                    return None
                await connection.execute(
                    "UPDATE agents SET active_version_id = $1, status = 'published', updated_at = now() "
                    "WHERE workspace_id = $2 AND id = $3 AND status <> 'archived'",
                    draft_id,
                    workspace_id,
                    agent_id,
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent_config.publish",
                    resource_type="agent_config_version",
                    resource_id=draft_id,
                    request_id=request_id,
                    reason=reason,
                    after={"version_number": row["version_number"]},
                )
            return _config_row(row)
        finally:
            await self.pool.release(connection)

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                """
                SELECT m.workspace_id, w.name AS workspace_name, m.user_id, m.role
                FROM workspace_memberships m
                JOIN workspaces w ON w.id = m.workspace_id
                WHERE m.workspace_id = $1 AND m.user_id = $2
                """,
                workspace_id,
                user_id,
            )
            return MembershipRow(**row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        connection = await self.pool.acquire()
        try:
            rows = await connection.fetch(
                """
                SELECT m.workspace_id, w.name AS workspace_name, m.user_id, m.role
                FROM workspace_memberships m
                JOIN workspaces w ON w.id = m.workspace_id
                WHERE m.user_id = $1
                ORDER BY w.name
                """,
                user_id,
            )
            return [MembershipRow(**row) for row in rows]
        finally:
            await self.pool.release(connection)

    # --- TASK-0004 c1: knowledge slice 1 (§1/§2/§4/§6) --------------------

    async def create_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        source_type: str,
        title: str,
        content: str,
        qa: list[dict[str, str]] | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        crawl_config: dict[str, object] | None = None,
    ) -> KnowledgeSourceRow:
        # Sanitize BEFORE anything is persisted or hashed (§1 "Sanitize
        # before persist") — the direct `sanitize(` call in this method's
        # own body is the seam
        # tests/invariants/test_knowledge_pii_persistence_boundary.py
        # proves statically.
        if qa is not None:
            sanitized_qa = [{"question": sanitize(p["question"]), "answer": sanitize(p["answer"])} for p in qa]
            rendered_content = "\n".join(f"Q: {p['question']}\nA: {p['answer']}" for p in sanitized_qa)
        else:
            sanitized_qa = None
            rendered_content = sanitize(content)
        content_sha256 = hashlib.sha256(rendered_content.encode("utf-8")).hexdigest()

        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source_id = uuid.uuid4()
                # ONE statement, crawl_config included (§16.1). An
                # insert-then-UPDATE would leave a url row with a NULL
                # crawl_config between the two, which migration 0011's
                # ck_knowledge_sources_crawl_config_pairs_with_url refuses
                # at the first statement — so the second step never runs
                # and the sequence fails at the database, not at review.
                # The schedule columns come from the SAME parsed config:
                # url_crawl.py:596 reads schedule_hours off the COLUMN and
                # calls it the decider, so a jsonb-only write would let the
                # displayed cadence and the scheduled one disagree.
                schedule_enabled, schedule_hours = _schedule_columns_from(crawl_config)
                await connection.execute(
                    "INSERT INTO knowledge_sources "
                    "(id, workspace_id, agent_id, source_type, title, crawl_config, "
                    " schedule_enabled, schedule_hours) "
                    "VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)",
                    source_id,
                    workspace_id,
                    agent_id,
                    source_type,
                    title,
                    json.dumps(crawl_config) if crawl_config is not None else None,
                    schedule_enabled,
                    schedule_hours,
                )
                version_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO knowledge_source_versions "
                    "(id, source_id, version, content_sha256, content, qa, status, created_by) "
                    "VALUES ($1, $2, 1, $3, $4, $5::jsonb, 'staged', $6)",
                    version_id,
                    source_id,
                    content_sha256,
                    rendered_content,
                    json.dumps(sanitized_qa) if sanitized_qa is not None else None,
                    actor_user_id,
                )
                row = await connection.fetchrow(
                    _SOURCE_SELECT_SQL + _SOURCE_GET_CLAUSE, workspace_id, agent_id, source_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.create",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    after={"source_type": source_type, "title": title, "version": 1},
                )
            assert row is not None
            return _source_row(row)
        finally:
            await self.pool.release(connection)

    async def append_source_version(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        content: str,
        qa: list[dict[str, str]] | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> SourceVersionRow | None:
        if qa is not None:
            sanitized_qa = [{"question": sanitize(p["question"]), "answer": sanitize(p["answer"])} for p in qa]
            rendered_content = "\n".join(f"Q: {p['question']}\nA: {p['answer']}" for p in sanitized_qa)
        else:
            sanitized_qa = None
            rendered_content = sanitize(content)
        content_sha256 = hashlib.sha256(rendered_content.encode("utf-8")).hexdigest()

        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT id, disabled_at FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    return None
                if source["disabled_at"] is not None:
                    raise SourceDisabledError(str(source_id))

                # `SELECT ... FOR UPDATE` (I4, `agentic_loop review round
                # 3, FIX A` shape — `tests/invariants/
                # test_read_then_write_atomicity.py`): reads the highest
                # existing version and INSERTs a new one derived from it,
                # so an unlocked read lets two concurrent appends compute
                # the same `next_version` and race on the `UNIQUE
                # (source_id, version)` constraint instead of serializing
                # cleanly. No `MAX(...)` aggregate here specifically
                # because Postgres rejects `FOR UPDATE` combined with an
                # aggregate function — `ORDER BY version DESC LIMIT 1`
                # locks the same single row an aggregate would have read.
                highest = await connection.fetchrow(
                    "SELECT version FROM knowledge_source_versions WHERE source_id = $1 "
                    "ORDER BY version DESC LIMIT 1 FOR UPDATE",
                    source_id,
                )
                next_version = (highest["version"] if highest is not None else 0) + 1
                version_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO knowledge_source_versions "
                    "(id, source_id, version, content_sha256, content, qa, status, created_by) "
                    "VALUES ($1, $2, $3, $4, $5, $6::jsonb, 'staged', $7)",
                    version_id,
                    source_id,
                    next_version,
                    content_sha256,
                    rendered_content,
                    json.dumps(sanitized_qa) if sanitized_qa is not None else None,
                    actor_user_id,
                )
                row = await connection.fetchrow(f"SELECT {_VERSION_COLUMNS} FROM knowledge_source_versions WHERE id = $1", version_id)
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.new_version",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    after={"version": next_version, "content_sha256": content_sha256},
                )
            assert row is not None
            return _version_row(row)
        finally:
            await self.pool.release(connection)

    async def update_source_title(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        title: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT title, disabled_at FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    return None
                if source["disabled_at"] is not None:
                    raise SourceDisabledError(str(source_id))

                await connection.execute(
                    "UPDATE knowledge_sources SET title = $1, updated_at = now() "
                    "WHERE workspace_id = $2 AND agent_id = $3 AND id = $4",
                    title,
                    workspace_id,
                    agent_id,
                    source_id,
                )
                row = await connection.fetchrow(
                    _SOURCE_SELECT_SQL + _SOURCE_GET_CLAUSE, workspace_id, agent_id, source_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.update",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    before={"title": source["title"]},
                    after={"title": title},
                )
            assert row is not None
            return _source_row(row)
        finally:
            await self.pool.release(connection)

    async def disable_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT disabled_at FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    return None
                if source["disabled_at"] is not None:
                    raise SourceAlreadyDisabledError(str(source_id))

                await connection.execute(
                    "UPDATE knowledge_sources SET disabled_at = now(), updated_at = now() "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                row = await connection.fetchrow(
                    _SOURCE_SELECT_SQL + _SOURCE_GET_CLAUSE, workspace_id, agent_id, source_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.disable",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    after={"disabled": True},
                )
            assert row is not None
            return _source_row(row)
        finally:
            await self.pool.release(connection)

    async def enable_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT disabled_at, active_version_id FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    return None

                was_disabled = source["disabled_at"] is not None
                cleared_active_version_id = source["active_version_id"] if was_disabled else None
                if was_disabled:
                    # `active_version_id` IS cleared here: disable leaves the
                    # pointer in the column, so an enable that did not clear
                    # it would return status="active" with a populated
                    # active_version — a source answering from a snapshot
                    # nobody re-approved (EXP-0010 / EXP-0002). §16.4's
                    # "leaves alone" forbids RESTORING a pointer, which this
                    # is not.
                    # `AND disabled_at IS NOT NULL` is this writer's GUARD,
                    # and it is in the SQL rather than only in the Python
                    # branch above so that
                    # tests/invariants/test_knowledge_activation_atomicity.py
                    # can see it: that check reads string literals, not
                    # control flow, and it now asserts each of the two
                    # permitted pointer-writers carries its guard verbatim.
                    # Redundant with the `if` at runtime, load-bearing
                    # statically — and it makes the write idempotent against
                    # a concurrent enable as well.
                    await connection.execute(
                        "UPDATE knowledge_sources "
                        "SET disabled_at = NULL, active_version_id = NULL, updated_at = now() "
                        "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 "
                        "AND disabled_at IS NOT NULL",
                        workspace_id,
                        agent_id,
                        source_id,
                    )
                # else: NO write at all. §16.4's idempotent enable is a
                # no-op, and an unconditional clear here would take an
                # already-enabled, currently-serving source offline — the
                # mirror-image availability defect.
                row = await connection.fetchrow(
                    _SOURCE_SELECT_SQL + _SOURCE_GET_CLAUSE, workspace_id, agent_id, source_id
                )
                # Audited even when the source was already enabled: the
                # no-op is idempotence, not absence of an action, and
                # dropping the event here would lose the record that
                # somebody acted (§16.4).
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.enable",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    # The cleared pointer id is recorded so the trail
                    # answers WHICH version stopped serving and when, not
                    # merely that an enable happened. `None` on the
                    # idempotent path, where nothing stopped serving.
                    after={
                        "disabled": False,
                        "was_disabled": was_disabled,
                        "cleared_active_version_id": (
                            str(cleared_active_version_id)
                            if cleared_active_version_id is not None
                            else None
                        ),
                    },
                )
            assert row is not None
            return _source_row(row)
        finally:
            await self.pool.release(connection)

    async def update_crawl_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        crawl_config: dict[str, object],
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> KnowledgeSourceRow | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT disabled_at FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    return None
                if source["disabled_at"] is not None:
                    raise SourceDisabledError(str(source_id))

                # No version row is inserted and `active_version_id` is not
                # in this SET list: the edit binds the NEXT sync and current
                # knowledge stays live (§16.2). A running crawl completes
                # under the config it started with, which is the stated
                # semantics rather than an accident — `url_crawl` reads the
                # config once at the top of its run.
                schedule_enabled, schedule_hours = _schedule_columns_from(crawl_config)
                await connection.execute(
                    "UPDATE knowledge_sources "
                    "SET crawl_config = $4::jsonb, schedule_enabled = $5, schedule_hours = $6, "
                    "    updated_at = now() "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3",
                    workspace_id,
                    agent_id,
                    source_id,
                    json.dumps(crawl_config),
                    schedule_enabled,
                    schedule_hours,
                )
                row = await connection.fetchrow(
                    _SOURCE_SELECT_SQL + _SOURCE_GET_CLAUSE, workspace_id, agent_id, source_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.crawl_config_update",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    after={"crawl_config": crawl_config},
                )
            assert row is not None
            return _source_row(row)
        finally:
            await self.pool.release(connection)

    async def get_source(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> KnowledgeSourceRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                _SOURCE_SELECT_SQL + _SOURCE_GET_CLAUSE, workspace_id, agent_id, source_id
            )
            return _source_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def list_source_versions(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> list[SourceVersionRow]:
        connection = await self.pool.acquire()
        try:
            # workspace_id/agent_id are re-verified via the source row so
            # a version_id from a different tenant's source can never be
            # listed, even though knowledge_source_versions itself has no
            # direct tenancy column (migration 0006's docstring).
            owner = await connection.fetchrow(
                "SELECT id FROM knowledge_sources WHERE workspace_id = $1 AND agent_id = $2 AND id = $3",
                workspace_id,
                agent_id,
                source_id,
            )
            if owner is None:
                return []
            rows = await connection.fetch(
                f"SELECT {_VERSION_COLUMNS} FROM knowledge_source_versions WHERE source_id = $1 ORDER BY version",
                source_id,
            )
            return [_version_row(r) for r in rows]
        finally:
            await self.pool.release(connection)

    async def get_source_version(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID, version_id: uuid.UUID
    ) -> SourceVersionRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                f"""
                SELECT {", ".join(f"v.{c.strip()}" for c in _VERSION_COLUMNS.split(","))}
                FROM knowledge_source_versions v
                JOIN knowledge_sources s ON s.id = v.source_id
                WHERE s.workspace_id = $1 AND s.agent_id = $2 AND s.id = $3 AND v.id = $4
                """,
                workspace_id,
                agent_id,
                source_id,
                version_id,
            )
            return _version_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def list_sources(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        limit: int | None = None,
        offset: int | None = None,
        q: str | None = None,
        source_type: str | None = None,
        status: str | None = None,
    ) -> list[KnowledgeSourceRow]:
        predicate, filter_params = _source_filter_sql(
            q=q, source_type=source_type, status=status, next_index=3
        )
        params: list[object] = [workspace_id, agent_id, *filter_params]
        page_clause = ""
        if limit is not None or offset is not None:
            page_clause = f" LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
            params += [limit, offset or 0]
        connection = await self.pool.acquire()
        try:
            # Written as ONE f-string at the call site, not assembled into a
            # local first, so `tests/invariants/test_read_then_write_atomicity
            # .py` can statically resolve the statement it is about to
            # classify. Its resolver reads a module constant and treats an
            # unresolvable interpolation as empty — which is exactly right
            # here: `predicate` and `page_clause` only ever add WHERE and
            # LIMIT text, never a FROM, a write keyword or a FOR UPDATE, so
            # the shape the checker sees is the shape that runs. A local
            # variable would have made the whole call invisible to it, which
            # is the silent-skip failure (E4) that checker exists to close.
            rows = await connection.fetch(
                f"{_SOURCE_SELECT_SQL} WHERE s.workspace_id = $1 AND s.agent_id = $2"
                f"{predicate} ORDER BY s.created_at, s.id{page_clause}",
                *params,
            )
            return [_source_row(r) for r in rows]
        finally:
            await self.pool.release(connection)

    async def count_sources(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        q: str | None = None,
        source_type: str | None = None,
        status: str | None = None,
    ) -> int:
        # Same builder as list_sources, so the page and the total can never
        # be computed under different predicates (§16.3).
        predicate, filter_params = _source_filter_sql(
            q=q, source_type=source_type, status=status, next_index=3
        )
        connection = await self.pool.acquire()
        try:
            # Same one-f-string shape as list_sources, for the same
            # static-resolvability reason.
            total = await connection.fetchval(
                "SELECT COUNT(*) FROM knowledge_sources s "
                f"WHERE s.workspace_id = $1 AND s.agent_id = $2{predicate}",
                workspace_id,
                agent_id,
                *filter_params,
            )
            return int(total)
        finally:
            await self.pool.release(connection)

    async def create_ingestion_job(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        request_id: str,
        actor_user_id: uuid.UUID | None = None,
        max_attempts: int,
        queue: str,
        inject_failure: bool = False,
    ) -> IngestionJobRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT active_version_id, disabled_at FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    raise SourceNotFoundError(str(source_id))
                if source["disabled_at"] is not None:
                    raise SourceDisabledError(str(source_id))

                existing_job = await connection.fetchrow(
                    "SELECT id, status, kind FROM ingestion_jobs WHERE source_id = $1 "
                    "AND status IN ('queued', 'running') FOR UPDATE",
                    source_id,
                )
                if existing_job is not None and existing_job["status"] == "running":
                    raise IngestionJobConflictError(str(source_id))
                # TASK-0012 (§13.1/§13.5): the open-job index is kind-blind
                # (module docstring of migration 0010), so `existing_job`
                # here may be a `rescan` row. Only a `queued` TRAIN row is
                # superseded; an open `rescan` row is a conflict instead —
                # never a supersession, never a new row (13.5: "Neither
                # kind ever supersedes the other").
                if existing_job is not None and existing_job["kind"] != "train":
                    raise IngestionJobConflictError(str(source_id))

                latest_version_id = await connection.fetchval(
                    "SELECT id FROM knowledge_source_versions WHERE source_id = $1 ORDER BY version DESC LIMIT 1",
                    source_id,
                )
                assert latest_version_id is not None, "a source always has at least one version once created (§1)"

                job_id = uuid.uuid4()
                # §11.4: supersede-then-insert, not insert-then-supersede
                # — the partial unique index allows only ONE open row per
                # source at any instant, so the old `queued` row must be
                # marked terminal (status flip only) BEFORE the new row is
                # inserted; `superseded_by` is set in a third statement,
                # once the new row actually exists to satisfy its own FK
                # (it cannot point at a row that isn't committed yet).
                if existing_job is not None:
                    await connection.execute(
                        "UPDATE ingestion_jobs SET status = 'superseded', finished_at = now() "
                        "WHERE id = $1 AND status = 'queued'",
                        existing_job["id"],
                    )
                await connection.execute(
                    "INSERT INTO ingestion_jobs "
                    "(id, source_id, source_version_id, status, kind, requested_by, request_id, "
                    "attempt, max_attempts, inject_failure, queue) "
                    "VALUES ($1, $2, $3, 'queued', 'train', $4, $5, 1, $6, $7, $8)",
                    job_id,
                    source_id,
                    latest_version_id,
                    actor_user_id,
                    request_id,
                    max_attempts,
                    inject_failure,
                    queue,
                )
                if existing_job is not None:
                    await connection.execute(
                        "UPDATE ingestion_jobs SET superseded_by = $1 WHERE id = $2", job_id, existing_job["id"]
                    )
                row = await connection.fetchrow(f"SELECT {_JOB_COLUMNS} FROM ingestion_jobs WHERE id = $1", job_id)
            assert row is not None
            return _job_row(row)
        finally:
            await self.pool.release(connection)

    async def enqueue_rescan_job(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        source_version_id: uuid.UUID,
        *,
        request_id: str,
        actor_user_id: uuid.UUID | None = None,
        max_attempts: int,
        queue: str,
    ) -> IngestionJobRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT id FROM knowledge_sources WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 "
                    "FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    raise SourceNotFoundError(str(source_id))

                # §13.1's kind-blind open-job index: at most one open row
                # (either kind) can exist for this source. Symmetric with
                # `create_ingestion_job`'s own rule — an open row of
                # EITHER kind is a conflict here, never a supersession.
                existing_job = await connection.fetchrow(
                    "SELECT id FROM ingestion_jobs WHERE source_id = $1 AND status IN ('queued', 'running') "
                    "FOR UPDATE",
                    source_id,
                )
                if existing_job is not None:
                    raise IngestionJobConflictError(str(source_id))

                job_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO ingestion_jobs "
                    "(id, source_id, source_version_id, status, kind, requested_by, request_id, "
                    "attempt, max_attempts, queue) "
                    "VALUES ($1, $2, $3, 'queued', 'rescan', $4, $5, 1, $6, $7)",
                    job_id,
                    source_id,
                    source_version_id,
                    actor_user_id,
                    request_id,
                    max_attempts,
                    queue,
                )
                # §13.5: "audits knowledge_source.rescan_requested
                # {version_id}" — in this same enqueue transaction.
                # `actor_user_id` is required here (unlike the column
                # above, which stays nullable for parity with
                # `create_ingestion_job`): the route (group d) is the
                # only caller and always supplies the requesting admin.
                assert actor_user_id is not None, "the rescan route always supplies the requesting admin"
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.rescan_requested",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    after={"version_id": str(source_version_id)},
                )
                row = await connection.fetchrow(f"SELECT {_JOB_COLUMNS} FROM ingestion_jobs WHERE id = $1", job_id)
            assert row is not None
            return _job_row(row)
        finally:
            await self.pool.release(connection)

    async def record_parse_result(
        self,
        version_id: uuid.UUID,
        *,
        content: str,
        content_sha256: str,
        job_id: uuid.UUID,
        lease_owner: str,
        now: datetime,
    ) -> bool:
        # `now` is accepted for clock-seam symmetry with `record_scan_result`
        # (see this method's Protocol docstring) but this write touches no
        # timestamp column, so it is not read here.
        del now
        connection = await self.pool.acquire()
        try:
            result = await connection.execute(
                "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 "
                "WHERE id = $3 AND content = '' AND status = 'staged' AND blob_id IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM ingestion_jobs WHERE id = $4 AND lease_owner = $5 AND status = 'running')",
                content,
                content_sha256,
                version_id,
                job_id,
                lease_owner,
            )
            return result == "UPDATE 1"
        finally:
            await self.pool.release(connection)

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
    ) -> bool:
        connection = await self.pool.acquire()
        try:
            result = await connection.execute(
                "UPDATE knowledge_source_versions SET scan_status = $1, scan_engine = $2, "
                "scan_signature_version = $3, scanned_at = $4 "
                "WHERE id = $5 "
                "AND EXISTS (SELECT 1 FROM ingestion_jobs WHERE id = $6 AND lease_owner = $7 AND status = 'running')",
                scan_status,
                scan_engine,
                scan_signature_version,
                scanned_at,
                version_id,
                job_id,
                lease_owner,
            )
            return result == "UPDATE 1"
        finally:
            await self.pool.release(connection)

    async def get_job(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, job_id: uuid.UUID
    ) -> IngestionJobRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                f"""
                SELECT {", ".join(f"j.{c.strip()}" for c in _JOB_COLUMNS.split(","))}
                FROM ingestion_jobs j
                JOIN knowledge_sources s ON s.id = j.source_id
                WHERE s.workspace_id = $1 AND s.agent_id = $2 AND j.id = $3
                """,
                workspace_id,
                agent_id,
                job_id,
            )
            return _job_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def _finalize_claim(self, connection: asyncpg.Connection, row: asyncpg.Record) -> ClaimedJob | None:
        """Shared by `claim_next_job`/`claim_job` (§11.2 step 1): a row
        was just claimed (status flipped to 'running', lease set) by the
        caller's own UPDATE; if its incremented `attempt` now exceeds
        `max_attempts`, mark it `failed` with `failure_kind='lease_expired'`
        IN THE SAME transaction and return `None` (never run its stages).
        `request_id` is nullable (a `source_sync`/`agent_sync` row may
        have none) — `translate` still needs a support code, so this
        falls back to the job id."""
        if row["attempt"] > row["max_attempts"]:
            support_code = row["request_id"] or str(row["id"])
            error = translate(IngestionFailureKind.LEASE_EXPIRED, support_code)
            await connection.execute(
                "UPDATE ingestion_jobs SET status = 'failed', failure_kind = $1, error = $2, finished_at = now(), "
                "lease_owner = NULL, lease_expires_at = NULL, heartbeat_at = NULL WHERE id = $3",
                IngestionFailureKind.LEASE_EXPIRED,
                error,
                row["id"],
            )
            return None
        return _claimed_job_row(row)

    async def claim_next_job(self, *, lease_owner: str, lease_seconds: int, queue: str) -> ClaimedJob | None:
        connection = await self.pool.acquire()
        try:
            while True:
                async with connection.transaction():
                    row = await connection.fetchrow(
                        """
                        WITH claimed AS (
                            UPDATE ingestion_jobs j
                               SET status = 'running',
                                   lease_owner = $1,
                                   lease_expires_at = now() + make_interval(secs => $2::double precision),
                                   heartbeat_at = now(),
                                   started_at = COALESCE(started_at, now()),
                                   attempt = CASE WHEN j.status = 'running' THEN j.attempt + 1 ELSE j.attempt END
                             WHERE j.id = (
                                 SELECT id FROM ingestion_jobs
                                  WHERE queue = $3
                                    AND (status = 'queued'
                                         OR (status = 'running' AND lease_expires_at < now()))
                                  ORDER BY created_at
                                  FOR UPDATE SKIP LOCKED
                                  LIMIT 1
                             )
                            RETURNING j.*
                        )
                        SELECT claimed.*, s.workspace_id, s.agent_id
                        FROM claimed
                        LEFT JOIN knowledge_sources s ON s.id = claimed.source_id
                        """,
                        lease_owner,
                        lease_seconds,
                        queue,
                    )
                    if row is None:
                        return None
                    result = await self._finalize_claim(connection, row)
                if result is not None:
                    return result
                # else: this row was exhausted and marked failed inside the
                # transaction above (already committed) — try the next one.
        finally:
            await self.pool.release(connection)

    async def claim_job(
        self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int, queue: str
    ) -> ClaimedJob | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                row = await connection.fetchrow(
                    """
                    WITH claimed AS (
                        UPDATE ingestion_jobs j
                           SET status = 'running',
                               lease_owner = $2,
                               lease_expires_at = now() + make_interval(secs => $3::double precision),
                               heartbeat_at = now(),
                               started_at = COALESCE(started_at, now()),
                               attempt = CASE WHEN j.status = 'running' THEN j.attempt + 1 ELSE j.attempt END
                         WHERE j.id = $1
                           AND j.queue = $4
                           AND (j.status = 'queued' OR (j.status = 'running' AND j.lease_expires_at < now()))
                        RETURNING j.*
                    )
                    SELECT claimed.*, s.workspace_id, s.agent_id
                    FROM claimed
                    LEFT JOIN knowledge_sources s ON s.id = claimed.source_id
                    """,
                    job_id,
                    lease_owner,
                    lease_seconds,
                    queue,
                )
                if row is None:
                    return None
                return await self._finalize_claim(connection, row)
        finally:
            await self.pool.release(connection)

    async def heartbeat_job(self, job_id: uuid.UUID, *, lease_owner: str, lease_seconds: int) -> bool:
        connection = await self.pool.acquire()
        try:
            result = await connection.execute(
                "UPDATE ingestion_jobs SET heartbeat_at = now(), "
                "lease_expires_at = now() + make_interval(secs => $3::double precision) "
                "WHERE id = $1 AND lease_owner = $2 AND status = 'running'",
                job_id,
                lease_owner,
                lease_seconds,
            )
            return result != "UPDATE 0"
        finally:
            await self.pool.release(connection)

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
    ) -> bool:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                job = await connection.fetchrow(
                    "SELECT source_id, kind FROM ingestion_jobs WHERE id = $1 AND lease_owner = $2 "
                    "AND status = 'running' FOR UPDATE",
                    job_id,
                    lease_owner,
                )
                if job is None:
                    return False
                await connection.execute(
                    "UPDATE ingestion_jobs SET status = 'failed', error = $1, failure_kind = $2, "
                    "finished_at = now(), lease_owner = NULL, lease_expires_at = NULL, heartbeat_at = NULL "
                    "WHERE id = $3",
                    error,
                    failure_kind,
                    job_id,
                )
                # TASK-0011 (§12.4): a claimed row's source_id is NULL for
                # kind='blob_reconcile' (migration 0009) — there is no
                # knowledge_sources row to join to and therefore no single
                # workspace to scope an audit event to. Recorded exception
                # (see this method's Protocol docstring): the status/error
                # write above still happens identically; only the
                # knowledge_sources lookup and the audit event are skipped
                # (TASK-0012: `extra_audit_events`, if any, are skipped
                # for the same reason).
                if job["source_id"] is None:
                    logger.warning(
                        "mark_job_failed: job %s (kind=%s) has no source_id — writing no audit event "
                        "(no workspace to scope it to); request_id=%s failure_kind=%s",
                        job_id,
                        job["kind"],
                        request_id,
                        failure_kind,
                    )
                    return True
                source = await connection.fetchrow(
                    "SELECT workspace_id FROM knowledge_sources WHERE id = $1", job["source_id"]
                )
                assert source is not None
                await write_audit_event(
                    connection,
                    workspace_id=source["workspace_id"],
                    actor_user_id=actor_user_id,
                    action="knowledge.train_failed",
                    resource_type="ingestion_job",
                    resource_id=job_id,
                    request_id=request_id,
                    after={"error": error, "failure_kind": failure_kind},
                )
                # TASK-0012 (§13.4): the malware-flagged branch's own
                # additional audit event, same transaction — see this
                # method's Protocol docstring.
                for spec in extra_audit_events or []:
                    await write_audit_event(
                        connection,
                        workspace_id=spec.workspace_id,
                        actor_user_id=actor_user_id,
                        action=spec.action,
                        resource_type="knowledge_source",
                        resource_id=job["source_id"],
                        request_id=request_id,
                        after=spec.after,
                    )
            return True
        finally:
            await self.pool.release(connection)

    async def mark_job_succeeded(
        self,
        job_id: uuid.UUID,
        *,
        lease_owner: str,
        actor_user_id: uuid.UUID,
        request_id: str,
        audit_events: list[AuditEventSpec],
    ) -> bool:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                result = await connection.execute(
                    "UPDATE ingestion_jobs SET status = 'succeeded', finished_at = now(), "
                    "lease_owner = NULL, lease_expires_at = NULL, heartbeat_at = NULL "
                    "WHERE id = $1 AND lease_owner = $2 AND status = 'running'",
                    job_id,
                    lease_owner,
                )
                if result.rsplit(" ", 1)[-1] == "0":
                    return False
                for spec in audit_events:
                    await write_audit_event(
                        connection,
                        workspace_id=spec.workspace_id,
                        actor_user_id=actor_user_id,
                        action=spec.action,
                        resource_type="ingestion_job",
                        resource_id=job_id,
                        request_id=request_id,
                        after=spec.after,
                    )
            return True
        finally:
            await self.pool.release(connection)

    async def enqueue_due_source_syncs(
        self, *, now: datetime, max_attempts: int, queue: str, requested_by: uuid.UUID
    ) -> int:
        connection = await self.pool.acquire()
        try:
            result = await connection.execute(
                """
                INSERT INTO ingestion_jobs
                    (id, source_id, source_version_id, status, kind, attempt, max_attempts, queue, requested_by)
                SELECT gen_random_uuid(), id, NULL, 'queued', 'source_sync', 1, $2, $3, $4
                FROM knowledge_sources
                WHERE schedule_enabled AND next_sync_at <= $1 AND disabled_at IS NULL
                  AND source_type = 'url'
                ON CONFLICT (source_id) WHERE status IN ('queued', 'running') DO NOTHING
                """,
                now,
                max_attempts,
                queue,
                requested_by,
            )
            # asyncpg's execute() returns "INSERT 0 N" for an INSERT.
            return int(result.rsplit(" ", 1)[-1])
        finally:
            await self.pool.release(connection)

    async def stage_chunks(
        self,
        source_version_id: uuid.UUID,
        chunks: list[tuple[int, str, list[float]]],
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> None:
        if not chunks:
            return
        connection = await self.pool.acquire()
        try:
            await connection.executemany(
                "INSERT INTO knowledge_chunks "
                "(id, workspace_id, agent_id, source_id, source_version_id, ordinal, text, embedding) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8::vector) "
                "ON CONFLICT (source_version_id, ordinal) DO NOTHING",
                [
                    (
                        uuid.uuid4(),
                        workspace_id,
                        agent_id,
                        source_id,
                        source_version_id,
                        ordinal,
                        text,
                        _vector_literal(embedding),
                    )
                    for ordinal, text, embedding in chunks
                ],
            )
        finally:
            await self.pool.release(connection)

    async def copy_chunks(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        from_version_id: uuid.UUID,
        to_version_id: uuid.UUID,
    ) -> None:
        connection = await self.pool.acquire()
        try:
            # gen_random_uuid() is a Postgres 13+ built-in (no pgcrypto
            # extension needed) — one INSERT...SELECT statement, not a
            # separate read then write (see Protocol docstring for why
            # that matters to the read-then-write-atomicity invariant).
            await connection.execute(
                """
                INSERT INTO knowledge_chunks
                    (id, workspace_id, agent_id, source_id, source_version_id, ordinal, text, embedding)
                SELECT gen_random_uuid(), workspace_id, agent_id, source_id, $1, ordinal, text, embedding
                FROM knowledge_chunks
                WHERE source_version_id = $2 AND workspace_id = $3 AND agent_id = $4 AND source_id = $5
                ON CONFLICT (source_version_id, ordinal) DO NOTHING
                """,
                to_version_id,
                from_version_id,
                workspace_id,
                agent_id,
                source_id,
            )
        finally:
            await self.pool.release(connection)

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
    ) -> bool:
        connection = await self.pool.acquire()
        try:
            try:
                async with connection.transaction():
                    updated = await connection.fetchrow(
                        _ACTIVATE_VERSION_CAS_SQL, version_id, source_id, workspace_id, expected_previous
                    )
                    if updated is None:
                        return False

                    # TASK-0010 (§11.2): guarded exactly like every other
                    # post-claim write — if this caller's lease was lost
                    # to a recovering claimant since it started, 0 rows
                    # match here and the sentinel below rolls back the
                    # CAS pointer flip that already ran in THIS
                    # transaction, so a lease-losing caller can never
                    # partially activate a version.
                    job_result = await connection.execute(
                        "UPDATE ingestion_jobs SET status = 'succeeded', finished_at = now(), "
                        "lease_owner = NULL, lease_expires_at = NULL, heartbeat_at = NULL "
                        "WHERE id = $1 AND lease_owner = $2 AND status = 'running'",
                        job_id,
                        lease_owner,
                    )
                    if job_result == "UPDATE 0":
                        raise _LeaseLostDuringActivation()

                    if expected_previous is not None:
                        await connection.execute(
                            "UPDATE knowledge_source_versions SET status = 'superseded' "
                            "WHERE id = $1 AND status = 'active'",
                            expected_previous,
                        )
                    await connection.execute(
                        "UPDATE knowledge_source_versions SET status = 'active' WHERE id = $1 AND status = 'staged'",
                        version_id,
                    )
                    await write_audit_event(
                        connection,
                        workspace_id=workspace_id,
                        actor_user_id=actor_user_id,
                        action="knowledge.train",
                        resource_type="knowledge_source",
                        resource_id=source_id,
                        request_id=request_id,
                        before={"active_version_id": str(expected_previous) if expected_previous else None},
                        after={"active_version_id": str(version_id)},
                    )
                return True
            except _LeaseLostDuringActivation:
                return False
        finally:
            await self.pool.release(connection)

    async def retrieve(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, embedding: list[float], *, limit: int
    ) -> list[RetrievedChunkRow]:
        connection = await self.pool.acquire()
        try:
            rows = await connection.fetch(
                """
                SELECT c.id, c.source_id, c.source_version_id, c.ordinal, c.text,
                       c.embedding <=> $1::vector AS distance,
                       p.canonical_url AS page_canonical_url,
                       pv.id AS page_version_id,
                       pv.fetched_at AS page_fetched_at
                FROM knowledge_chunks c
                JOIN knowledge_sources s ON s.id = c.source_id
                LEFT JOIN knowledge_page_versions pv ON pv.id = c.page_version_id
                LEFT JOIN knowledge_pages p ON p.id = pv.page_id
                WHERE c.workspace_id = $2 AND c.agent_id = $3
                  AND c.source_version_id = s.active_version_id
                  AND s.disabled_at IS NULL
                  -- §15.4. The IS NULL arm is NOT optional: text, Q&A and
                  -- file chunks have no page and must still be returned.
                  -- Tombstone = membership absence; knowledge_pages.
                  -- tombstoned_at is a UI hint and is deliberately not
                  -- read here.
                  AND (
                      c.page_version_id IS NULL
                      OR EXISTS (
                          SELECT 1 FROM knowledge_source_version_pages m
                          WHERE m.source_version_id = s.active_version_id
                            AND m.page_version_id = c.page_version_id
                      )
                  )
                ORDER BY distance ASC
                LIMIT $4
                """,
                _vector_literal(embedding),
                workspace_id,
                agent_id,
                limit,
            )
            return [
                RetrievedChunkRow(
                    chunk_id=r["id"],
                    source_id=r["source_id"],
                    source_version_id=r["source_version_id"],
                    ordinal=r["ordinal"],
                    text=r["text"],
                    distance=float(r["distance"]),
                    page_canonical_url=r["page_canonical_url"],
                    page_version_id=r["page_version_id"],
                    page_fetched_at=r["page_fetched_at"],
                )
                for r in rows
            ]
        finally:
            await self.pool.release(connection)

    # --- TASK-0015: URL snapshot model (§15.1-§15.4, §15.9, ADR 0042) ----

    async def upsert_page(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        canonical_url: str,
        now: datetime,
    ) -> PageRow:
        connection = await self.pool.acquire()
        try:
            # ON CONFLICT DO UPDATE, not DO NOTHING: `DO NOTHING` returns
            # NO row on conflict, which would make the idempotent call
            # (the common case — a page seen on every crawl) return None.
            # The SET is a deliberate no-op write of the conflicting row's
            # own value; first_seen_at is never touched (§15.2: it is
            # fixed for the life of the page).
            row = await connection.fetchrow(
                """
                INSERT INTO knowledge_pages
                    (id, workspace_id, agent_id, source_id, canonical_url, first_seen_at)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT (source_id, canonical_url)
                DO UPDATE SET canonical_url = EXCLUDED.canonical_url
                RETURNING id, workspace_id, agent_id, source_id, canonical_url,
                          first_seen_at, tombstoned_at
                """,
                uuid.uuid4(),
                workspace_id,
                agent_id,
                source_id,
                canonical_url,
                now,
            )
            assert row is not None, "ON CONFLICT DO UPDATE ... RETURNING always yields a row"
            return _page_row(row)
        finally:
            await self.pool.release(connection)

    async def get_active_page_version(
        self, source_id: uuid.UUID, *, canonical_url: str
    ) -> PageVersionRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                """
                SELECT pv.id, pv.page_id, pv.fetched_at, pv.http_status,
                       pv.content_sha256, pv.content, pv.byte_size
                FROM knowledge_page_versions pv
                JOIN knowledge_pages p ON p.id = pv.page_id
                JOIN knowledge_sources s ON s.id = p.source_id
                JOIN knowledge_source_version_pages m
                     ON m.page_version_id = pv.id AND m.source_version_id = s.active_version_id
                WHERE p.source_id = $1 AND p.canonical_url = $2
                """,
                source_id,
                canonical_url,
            )
            return None if row is None else _page_version_row(row)
        finally:
            await self.pool.release(connection)

    async def insert_page_version(
        self,
        page_id: uuid.UUID,
        *,
        fetched_at: datetime,
        http_status: int,
        content_sha256: str,
        content: str,
        byte_size: int,
    ) -> PageVersionRow:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                """
                INSERT INTO knowledge_page_versions
                    (id, page_id, fetched_at, http_status, content_sha256, content, byte_size)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING id, page_id, fetched_at, http_status, content_sha256, content, byte_size
                """,
                uuid.uuid4(),
                page_id,
                fetched_at,
                http_status,
                content_sha256,
                content,
                byte_size,
            )
            assert row is not None
            return _page_version_row(row)
        finally:
            await self.pool.release(connection)

    async def add_snapshot_member(
        self, source_version_id: uuid.UUID, page_version_id: uuid.UUID, *, ordinal: int
    ) -> None:
        connection = await self.pool.acquire()
        try:
            # DO NOTHING on the composite primary key: re-adding the same
            # member to the same snapshot is a no-op, not a 500. The key
            # still forbids the duplicate row itself, which is what the
            # migration proof asserts against a raw INSERT.
            await connection.execute(
                "INSERT INTO knowledge_source_version_pages (source_version_id, page_version_id, ordinal) "
                "VALUES ($1, $2, $3) ON CONFLICT (source_version_id, page_version_id) DO NOTHING",
                source_version_id,
                page_version_id,
                ordinal,
            )
        finally:
            await self.pool.release(connection)

    async def copy_chunks_by_reference(
        self, source_version_id: uuid.UUID, page_version_id: uuid.UUID
    ) -> int:
        connection = await self.pool.acquire()
        try:
            # One INSERT ... SELECT. `text` and `embedding` are copied
            # column-to-column inside Postgres: no vector is formatted in
            # Python and no embedding provider is constructed (§15.3).
            #
            # `target` resolves the owning source from the NEW snapshot
            # itself and the SELECT copies only chunks of that same source
            # sitting in that source's currently-active snapshot. Tenancy
            # is therefore structural: a `page_version_id` belonging to
            # another tenant matches no row rather than being copied in.
            #
            # knowledge_chunks carries UNIQUE (source_version_id, ordinal),
            # and a snapshot's ordinals are shared across all its pages, so
            # the copied rows are numbered from one past the highest
            # ordinal already present in the target snapshot — computed in
            # the same statement, so two pages copied in sequence cannot
            # collide — but only against copies that have already
            # COMMITTED, which is why the advisory lock below is not
            # optional.
            async with connection.transaction():
                # A crawl copies up to KNOWLEDGE_CRAWL_CONCURRENCY pages at
                # once into the same target snapshot. Without this,
                # overlapping calls each read the same MAX(ordinal) before
                # either commits, compute the same base and one dies on
                # UNIQUE (source_version_id, ordinal) — a read-then-write
                # race, and the frozen signature gives the caller no way to
                # see that it must serialise. The lock is keyed on the
                # target snapshot (so two different snapshots never wait on
                # each other) and is released at commit by construction.
                await connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))", str(source_version_id)
                )
                result = await connection.execute(
                    """
                WITH target AS (
                    SELECT sv.id AS source_version_id, sv.source_id, s.active_version_id
                    FROM knowledge_source_versions sv
                    JOIN knowledge_sources s ON s.id = sv.source_id
                    WHERE sv.id = $1
                ),
                base AS (
                    SELECT COALESCE(MAX(ordinal), -1) AS highest
                    FROM knowledge_chunks
                    WHERE source_version_id = $1
                )
                INSERT INTO knowledge_chunks
                    (id, workspace_id, agent_id, source_id, source_version_id,
                     ordinal, text, embedding, page_version_id)
                SELECT gen_random_uuid(), c.workspace_id, c.agent_id, c.source_id,
                       t.source_version_id,
                       base.highest + row_number() OVER (ORDER BY c.ordinal),
                       c.text, c.embedding, c.page_version_id
                FROM knowledge_chunks c
                JOIN target t ON t.source_id = c.source_id
                CROSS JOIN base
                WHERE c.source_version_id = t.active_version_id
                  AND c.page_version_id = $2
                """,
                    source_version_id,
                    page_version_id,
                )
            # asyncpg's execute() returns "INSERT 0 N" for an INSERT.
            return int(result.rsplit(" ", 1)[-1])
        finally:
            await self.pool.release(connection)

    async def record_sync_outcome(
        self,
        source_id: uuid.UUID,
        *,
        now: datetime,
        ok: bool,
        error: str | None,
        schedule_hours: int,
    ) -> None:
        connection = await self.pool.acquire()
        try:
            if ok:
                await connection.execute(
                    """
                    UPDATE knowledge_sources
                    SET consecutive_sync_failures = 0,
                        last_sync_error = NULL,
                        next_sync_at = $2::timestamptz + make_interval(hours => $3),
                        updated_at = now()
                    WHERE id = $1
                    """,
                    source_id,
                    now,
                    schedule_hours,
                )
                return
            # §15.9's backoff, computed in SQL so the increment and the
            # schedule it implies are one atomic read-modify-write: two
            # workers reporting a failure for the same source cannot both
            # read `n` and both write `n + 1`.
            #
            # `LEAST(consecutive_sync_failures + 1, 3)` is the "3rd and
            # beyond stays at 24 h" rule — the SQL spelling of
            # `[1h, 4h, 24h][min(n, 3) - 1]`, and the reason a 4th
            # consecutive failure does not index off the end of the list.
            await connection.execute(
                """
                UPDATE knowledge_sources
                SET consecutive_sync_failures = consecutive_sync_failures + 1,
                    last_sync_error = $3,
                    next_sync_at = $2::timestamptz + (ARRAY[
                        interval '1 hour', interval '4 hours', interval '24 hours'
                    ])[LEAST(consecutive_sync_failures + 1, 3)],
                    updated_at = now()
                WHERE id = $1
                """,
                source_id,
                now,
                error,
            )
        finally:
            await self.pool.release(connection)

    async def enqueue_agent_syncs(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        max_attempts: int,
        queue: str,
        requested_by: uuid.UUID,
        request_id: str,
    ) -> AgentSyncEnqueueResult:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # The eligible set and the insert are read in ONE
                # transaction so `already_queued` is exactly "eligible
                # minus enqueued" as of a single instant — deriving it
                # from a second, later query would be a TOCTOU against the
                # very index this method relies on.
                eligible = await connection.fetch(
                    "SELECT id FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 "
                    "  AND source_type = 'url' AND disabled_at IS NULL "
                    "ORDER BY created_at",
                    workspace_id,
                    agent_id,
                )
                inserted = await connection.fetch(
                    """
                    INSERT INTO ingestion_jobs
                        (id, source_id, source_version_id, status, kind, attempt, max_attempts,
                         queue, requested_by)
                    SELECT gen_random_uuid(), id, NULL, 'queued', 'source_sync', 1, $3, $4, $5
                    FROM knowledge_sources
                    WHERE workspace_id = $1 AND agent_id = $2
                      AND source_type = 'url' AND disabled_at IS NULL
                    ON CONFLICT (source_id) WHERE status IN ('queued', 'running') DO NOTHING
                    RETURNING id, source_id
                    """,
                    workspace_id,
                    agent_id,
                    max_attempts,
                    queue,
                    requested_by,
                )
                enqueued_sources = {r["source_id"] for r in inserted}
                already_queued = [r["id"] for r in eligible if r["id"] not in enqueued_sources]
                # Inside the transaction, deliberately: the audit row and
                # the fan-out succeed or fail together. An audit trail
                # saying a sync was requested when no job was created is
                # a lie the trail itself can never correct.
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=requested_by,
                    action="knowledge_source.sync_requested",
                    resource_type="agent",
                    resource_id=agent_id,
                    request_id=request_id,
                    after={
                        "enqueued_count": len(inserted),
                        "already_queued_count": len(already_queued),
                    },
                )
            return AgentSyncEnqueueResult(
                enqueued=[r["id"] for r in inserted],
                already_queued=already_queued,
            )
        finally:
            await self.pool.release(connection)

    async def get_source_sync_state(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> SourceSyncStateRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                """
                SELECT s.id, s.source_type, s.active_version_id, s.disabled_at,
                       s.schedule_enabled, s.schedule_hours, s.next_sync_at,
                       s.last_sync_error, s.consecutive_sync_failures,
                       (SELECT count(*) FROM knowledge_source_version_pages m
                        WHERE m.source_version_id = s.active_version_id) AS page_count,
                       (SELECT count(*) FROM knowledge_pages p
                        WHERE p.source_id = s.id AND p.tombstoned_at IS NOT NULL) AS tombstoned_count
                FROM knowledge_sources s
                WHERE s.workspace_id = $1 AND s.agent_id = $2 AND s.id = $3
                """,
                workspace_id,
                agent_id,
                source_id,
            )
            if row is None:
                return None
            return SourceSyncStateRow(
                source_id=row["id"],
                source_type=row["source_type"],
                active_version_id=row["active_version_id"],
                disabled_at=row["disabled_at"],
                schedule_enabled=row["schedule_enabled"],
                schedule_hours=row["schedule_hours"],
                next_sync_at=row["next_sync_at"],
                last_sync_error=row["last_sync_error"],
                consecutive_sync_failures=row["consecutive_sync_failures"],
                page_count=int(row["page_count"]),
                tombstoned_count=int(row["tombstoned_count"]),
            )
        finally:
            await self.pool.release(connection)

    async def tombstone_pages_absent_from(
        self, source_id: uuid.UUID, source_version_id: uuid.UUID, *, now: datetime
    ) -> int:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # A page that came back is no longer gone. Clearing first
                # means the two statements cannot both touch one row.
                await connection.execute(
                    """
                    UPDATE knowledge_pages p
                    SET tombstoned_at = NULL
                    WHERE p.source_id = $1 AND p.tombstoned_at IS NOT NULL
                      AND EXISTS (
                          SELECT 1 FROM knowledge_source_version_pages m
                          JOIN knowledge_page_versions pv ON pv.id = m.page_version_id
                          WHERE m.source_version_id = $2 AND pv.page_id = p.id
                      )
                    """,
                    source_id,
                    source_version_id,
                )
                result = await connection.execute(
                    """
                    UPDATE knowledge_pages p
                    SET tombstoned_at = $3
                    WHERE p.source_id = $1 AND p.tombstoned_at IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM knowledge_source_version_pages m
                          JOIN knowledge_page_versions pv ON pv.id = m.page_version_id
                          WHERE m.source_version_id = $2 AND pv.page_id = p.id
                      )
                    """,
                    source_id,
                    source_version_id,
                    now,
                )
            # asyncpg's execute() returns "UPDATE N".
            return int(result.rsplit(" ", 1)[-1])
        finally:
            await self.pool.release(connection)

    async def record_job_progress(
        self, job_id: uuid.UUID, *, progress: dict[str, Any], lease_owner: str
    ) -> bool:
        connection = await self.pool.acquire()
        try:
            result = await connection.execute(
                "UPDATE ingestion_jobs SET progress = $3::jsonb "
                "WHERE id = $1 AND lease_owner = $2 AND status = 'running'",
                job_id,
                lease_owner,
                json.dumps(progress),
            )
            return result != "UPDATE 0"
        finally:
            await self.pool.release(connection)

    async def stage_page_chunks(
        self,
        source_version_id: uuid.UUID,
        page_version_id: uuid.UUID,
        chunks: list[tuple[str, list[float]]],
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> int:
        if not chunks:
            return 0
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # The SAME lock copy_chunks_by_reference takes, keyed on
                # the same snapshot. A crawl stages its changed pages and
                # copies its unchanged ones into one snapshot at the same
                # time; both number their rows from the snapshot's current
                # maximum, so a lock held by only one of them lets the
                # other read a stale maximum and lose rows to
                # ON CONFLICT DO NOTHING — silently, which is the whole
                # reason this is a lock and not a retry.
                await connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))", str(source_version_id)
                )
                # ONE statement: the highest existing ordinal is read in
                # a CTE of the very INSERT that consumes it, so there is
                # no read-then-write pair to protect
                # (tests/invariants/test_read_then_write_atomicity.py
                # rightly flags the two-statement form — a separate
                # SELECT MAX() followed by an INSERT is the same TOCTOU
                # shape this repository has closed elsewhere, and the
                # advisory lock above is a guard the static check cannot
                # see and callers should not have to trust).
                # `unnest(...) WITH ORDINALITY` supplies both the row set
                # and its 1-based position, which is the ordinal offset.
                await connection.execute(
                    """
                    WITH base AS (
                        SELECT COALESCE(MAX(ordinal), -1) AS highest
                        FROM knowledge_chunks
                        WHERE source_version_id = $1
                    )
                    INSERT INTO knowledge_chunks
                        (id, workspace_id, agent_id, source_id, source_version_id,
                         ordinal, text, embedding, page_version_id)
                    SELECT gen_random_uuid(), $3, $4, $5, $1,
                           base.highest + t.n, t.text, t.embedding::vector, $2
                    FROM unnest($6::text[], $7::text[]) WITH ORDINALITY AS t(text, embedding, n)
                    CROSS JOIN base
                    """,
                    source_version_id,
                    page_version_id,
                    workspace_id,
                    agent_id,
                    source_id,
                    [text for text, _ in chunks],
                    [_vector_literal(embedding) for _, embedding in chunks],
                )
            # No ON CONFLICT clause: under the lock the ordinals cannot
            # collide, so a unique violation here is a real defect and
            # must surface rather than be swallowed into a short count.
            return len(chunks)
        finally:
            await self.pool.release(connection)

    # --- TASK-0011: file storage foundation (§12, ADR 0039) --------------

    async def reserve_blob(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, *, expected_bytes: int, content_type: str, quota_bytes: int
    ) -> BlobRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # Created with the caller's quota_bytes ONLY on first use
                # (ON CONFLICT DO NOTHING) — an existing row keeps
                # whatever quota it already has.
                await connection.execute(
                    "INSERT INTO workspace_storage (workspace_id, used_bytes, quota_bytes) "
                    "VALUES ($1, 0, $2) ON CONFLICT (workspace_id) DO NOTHING",
                    workspace_id,
                    quota_bytes,
                )
                storage = await connection.fetchrow(
                    "SELECT used_bytes, quota_bytes FROM workspace_storage WHERE workspace_id = $1 FOR UPDATE",
                    workspace_id,
                )
                assert storage is not None, "the INSERT ... ON CONFLICT DO NOTHING above guarantees a row exists"
                if storage["used_bytes"] + expected_bytes > storage["quota_bytes"]:
                    raise StorageQuotaExceededError(str(workspace_id))

                blob_id = uuid.uuid4()
                # UUID-derived key, never user text (§12.2's local-adapter
                # key shape) — the object under this key does not exist
                # yet; the caller (group b/c) streams it after this
                # method returns.
                key = f"{blob_id.hex[:2]}/{blob_id}"
                await connection.execute(
                    "UPDATE workspace_storage SET used_bytes = used_bytes + $1, updated_at = now() "
                    "WHERE workspace_id = $2",
                    expected_bytes,
                    workspace_id,
                )
                await connection.execute(
                    "INSERT INTO knowledge_blobs "
                    "(id, workspace_id, agent_id, key, expected_bytes, content_type, state) "
                    "VALUES ($1, $2, $3, $4, $5, $6, 'reserved')",
                    blob_id,
                    workspace_id,
                    agent_id,
                    key,
                    expected_bytes,
                    content_type,
                )
                row = await connection.fetchrow(f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs WHERE id = $1", blob_id)
            assert row is not None
            return _blob_row(row)
        finally:
            await self.pool.release(connection)

    async def mark_blob_written(self, blob_id: uuid.UUID, *, actual_bytes: int, sha256: str) -> BlobRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                current = await connection.fetchrow(
                    "SELECT state FROM knowledge_blobs WHERE id = $1 FOR UPDATE", blob_id
                )
                if current is None or current["state"] != "reserved":
                    raise BlobNotAvailableError(str(blob_id))
                await connection.execute(
                    "UPDATE knowledge_blobs SET state = 'written', actual_bytes = $1, sha256 = $2 WHERE id = $3",
                    actual_bytes,
                    sha256,
                    blob_id,
                )
                row = await connection.fetchrow(f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs WHERE id = $1", blob_id)
            assert row is not None
            return _blob_row(row)
        finally:
            await self.pool.release(connection)

    async def release_blob(
        self,
        blob_id: uuid.UUID,
        *,
        reason_kind: str,
        byte_size: int,
        mime_declared: str,
        actor_user_id: uuid.UUID,
        request_id: str,
    ) -> None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                blob = await connection.fetchrow(
                    "SELECT workspace_id, expected_bytes FROM knowledge_blobs WHERE id = $1 FOR UPDATE",
                    blob_id,
                )
                if blob is None:
                    raise BlobNotAvailableError(str(blob_id))
                await connection.execute("UPDATE knowledge_blobs SET state = 'deleted' WHERE id = $1", blob_id)
                await connection.execute(
                    "UPDATE workspace_storage SET used_bytes = used_bytes - $1, updated_at = now() "
                    "WHERE workspace_id = $2",
                    blob["expected_bytes"],
                    blob["workspace_id"],
                )
                # EXACTLY {reason_kind, byte_size, mime_declared} — never the
                # filename or any content (§12.3's own closing sentence,
                # Protocol docstring above).
                await write_audit_event(
                    connection,
                    workspace_id=blob["workspace_id"],
                    actor_user_id=actor_user_id,
                    action="knowledge_source.upload_refused",
                    resource_type="knowledge_blob",
                    resource_id=blob_id,
                    request_id=request_id,
                    after={"reason_kind": reason_kind, "byte_size": byte_size, "mime_declared": mime_declared},
                )
        finally:
            await self.pool.release(connection)

    async def finalize_file_source(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        blob_id: uuid.UUID,
        title: str,
        file_name: str,
        mime_type: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        rename: Callable[[], Awaitable[None]],
    ) -> KnowledgeSourceRow:
        # Sanitized directly in this method's own body — same seam
        # `create_source`/`append_source_version` use
        # (tests/invariants/test_knowledge_pii_persistence_boundary.py's
        # static check). The content itself is always empty until
        # TASK-0012 feeds real extracted text into finalize (module
        # docstring, ADR 0039 decision 5); sanitizing it is a no-op today
        # but keeps every INSERT into knowledge_source_versions running
        # through the one PII seam, with no special-cased exception for a
        # file version.
        content = sanitize("")
        content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()

        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                blob = await connection.fetchrow(
                    "SELECT expected_bytes, actual_bytes, sha256, state FROM knowledge_blobs "
                    "WHERE id = $1 AND workspace_id = $2 AND agent_id = $3 FOR UPDATE",
                    blob_id,
                    workspace_id,
                    agent_id,
                )
                if blob is None or blob["state"] != "written":
                    raise BlobNotAvailableError(str(blob_id))

                source_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title) "
                    "VALUES ($1, $2, $3, 'file', $4)",
                    source_id,
                    workspace_id,
                    agent_id,
                    title,
                )
                version_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO knowledge_source_versions "
                    "(id, source_id, version, content_sha256, content, qa, status, created_by, "
                    " file_name, mime_type, byte_size, blob_id, blob_sha256, scan_status, scan_engine) "
                    "VALUES ($1, $2, 1, $3, $4, NULL, 'staged', $5, $6, $7, $8, $9, $10, 'pending', NULL)",
                    version_id,
                    source_id,
                    content_sha256,
                    content,
                    actor_user_id,
                    file_name,
                    mime_type,
                    blob["actual_bytes"],
                    blob_id,
                    blob["sha256"],
                )
                await connection.execute(
                    "UPDATE knowledge_blobs SET state = 'finalized', source_version_id = $1, finalized_at = now() "
                    "WHERE id = $2",
                    version_id,
                    blob_id,
                )
                delta = blob["actual_bytes"] - blob["expected_bytes"]
                await connection.execute(
                    "UPDATE workspace_storage SET used_bytes = used_bytes + $1, updated_at = now() "
                    "WHERE workspace_id = $2",
                    delta,
                    workspace_id,
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.upload",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    after={"file_name": file_name, "mime_type": mime_type, "version": 1},
                )
                row = await connection.fetchrow(
                    _SOURCE_SELECT_SQL + _SOURCE_GET_CLAUSE, workspace_id, agent_id, source_id
                )
                # Issued LAST, immediately before commit (§12.3 step 6) —
                # a raise here rolls back every write above, including the
                # blob's own state flip, leaving it `written` for the
                # reconciler and no version/source/audit row behind.
                await rename()
            assert row is not None
            return _source_row(row)
        finally:
            await self.pool.release(connection)

    async def finalize_file_version(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        blob_id: uuid.UUID,
        file_name: str,
        mime_type: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        rename: Callable[[], Awaitable[None]],
    ) -> SourceVersionRow | None:
        # Sanitized directly here too — see finalize_file_source's own
        # comment; same static seam, same reason.
        content = sanitize("")
        content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()

        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT id, disabled_at FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    return None
                if source["disabled_at"] is not None:
                    raise SourceDisabledError(str(source_id))

                blob = await connection.fetchrow(
                    "SELECT expected_bytes, actual_bytes, sha256, state FROM knowledge_blobs "
                    "WHERE id = $1 AND workspace_id = $2 AND agent_id = $3 FOR UPDATE",
                    blob_id,
                    workspace_id,
                    agent_id,
                )
                if blob is None or blob["state"] != "written":
                    raise BlobNotAvailableError(str(blob_id))

                highest = await connection.fetchrow(
                    "SELECT version FROM knowledge_source_versions WHERE source_id = $1 "
                    "ORDER BY version DESC LIMIT 1 FOR UPDATE",
                    source_id,
                )
                next_version = (highest["version"] if highest is not None else 0) + 1
                version_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO knowledge_source_versions "
                    "(id, source_id, version, content_sha256, content, qa, status, created_by, "
                    " file_name, mime_type, byte_size, blob_id, blob_sha256, scan_status, scan_engine) "
                    "VALUES ($1, $2, $3, $4, $5, NULL, 'staged', $6, $7, $8, $9, $10, $11, 'pending', NULL)",
                    version_id,
                    source_id,
                    next_version,
                    content_sha256,
                    content,
                    actor_user_id,
                    file_name,
                    mime_type,
                    blob["actual_bytes"],
                    blob_id,
                    blob["sha256"],
                )
                await connection.execute(
                    "UPDATE knowledge_blobs SET state = 'finalized', source_version_id = $1, finalized_at = now() "
                    "WHERE id = $2",
                    version_id,
                    blob_id,
                )
                delta = blob["actual_bytes"] - blob["expected_bytes"]
                await connection.execute(
                    "UPDATE workspace_storage SET used_bytes = used_bytes + $1, updated_at = now() "
                    "WHERE workspace_id = $2",
                    delta,
                    workspace_id,
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.upload",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    after={"file_name": file_name, "mime_type": mime_type, "version": next_version},
                )
                row = await connection.fetchrow(
                    f"SELECT {_VERSION_COLUMNS} FROM knowledge_source_versions WHERE id = $1", version_id
                )
                await rename()
            assert row is not None
            return _version_row(row)
        finally:
            await self.pool.release(connection)

    async def get_blob(self, workspace_id: uuid.UUID, agent_id: uuid.UUID, blob_id: uuid.UUID) -> BlobRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs WHERE id = $1 AND workspace_id = $2 AND agent_id = $3",
                blob_id,
                workspace_id,
                agent_id,
            )
            return _blob_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def begin_download(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        version_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        request_id: str,
    ) -> tuple[SourceVersionRow, BlobRow]:
        connection = await self.pool.acquire()
        try:
            # TASK-0012 (§13.6): the flagged-refusal 409 must be raised
            # AFTER the transaction below commits — its own
            # `download_refused` audit write must survive, unlike the
            # `SourceNotFoundError`/`BlobNotAvailableError` raises further
            # down, which fire before anything in this transaction has
            # written, so an implicit rollback there loses nothing.
            refused = False
            async with connection.transaction():
                version_record = await connection.fetchrow(
                    f"""
                    SELECT {", ".join(f"v.{c.strip()}" for c in _VERSION_COLUMNS.split(","))}
                    FROM knowledge_source_versions v
                    JOIN knowledge_sources s ON s.id = v.source_id
                    WHERE s.workspace_id = $1 AND s.agent_id = $2 AND s.id = $3 AND v.id = $4
                    """,
                    workspace_id,
                    agent_id,
                    source_id,
                    version_id,
                )
                if version_record is None:
                    raise SourceNotFoundError(str(version_id))
                version = _version_row(version_record)
                blob_record = (
                    await connection.fetchrow(
                        f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs "
                        "WHERE id = $1 AND workspace_id = $2 AND agent_id = $3 FOR SHARE",
                        version.blob_id,
                        workspace_id,
                        agent_id,
                    )
                    if version.blob_id is not None
                    else None
                )
                if blob_record is None:
                    raise BlobNotAvailableError(str(version_id))
                blob = _blob_row(blob_record)
                if blob.state != "finalized":
                    raise BlobNotAvailableError(str(version_id))
                # TASK-0012 (§13.6): a flagged version's bytes are
                # withheld — checked in the SAME `FOR SHARE` transaction
                # as the blob-state check above, before any byte is read,
                # and audited `knowledge_source.download_refused` INSTEAD
                # of `knowledge_source.download` (never both).
                if version.scan_status == "flagged":
                    await write_audit_event(
                        connection,
                        workspace_id=workspace_id,
                        actor_user_id=actor_user_id,
                        action="knowledge_source.download_refused",
                        resource_type="knowledge_source",
                        resource_id=source_id,
                        request_id=request_id,
                        after={"version_id": str(version_id), "reason_kind": "malware_flagged"},
                    )
                    refused = True
                else:
                    await write_audit_event(
                        connection,
                        workspace_id=workspace_id,
                        actor_user_id=actor_user_id,
                        action="knowledge_source.download",
                        resource_type="knowledge_source",
                        resource_id=source_id,
                        request_id=request_id,
                        after={"version_id": str(version_id), "byte_size": blob.actual_bytes or 0},
                    )
            if refused:
                raise BlobNotAvailableError(str(version_id))
            return version, blob
        finally:
            await self.pool.release(connection)

    async def agent_storage_summary(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentStorageSummary:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                "SELECT COALESCE(SUM(actual_bytes), 0) AS finalized_bytes, COUNT(*) AS version_count "
                "FROM knowledge_blobs WHERE workspace_id = $1 AND agent_id = $2 AND state = 'finalized'",
                workspace_id,
                agent_id,
            )
            assert row is not None
            return AgentStorageSummary(
                finalized_bytes=int(row["finalized_bytes"]), version_count=int(row["version_count"])
            )
        finally:
            await self.pool.release(connection)

    async def workspace_storage_summary(
        self, workspace_id: uuid.UUID, *, readable_agent_ids: list[uuid.UUID]
    ) -> WorkspaceStorageSummary:
        connection = await self.pool.acquire()
        try:
            storage = await connection.fetchrow(
                "SELECT used_bytes, quota_bytes FROM workspace_storage WHERE workspace_id = $1", workspace_id
            )
            used_bytes = int(storage["used_bytes"]) if storage is not None else 0
            quota_bytes = int(storage["quota_bytes"]) if storage is not None else 0

            total = await connection.fetchrow(
                "SELECT COALESCE(SUM(actual_bytes), 0) AS finalized_bytes FROM knowledge_blobs "
                "WHERE workspace_id = $1 AND state = 'finalized'",
                workspace_id,
            )
            assert total is not None
            finalized_bytes = int(total["finalized_bytes"])

            by_agent: list[AgentStorageSummary] = []
            if readable_agent_ids:
                rows = await connection.fetch(
                    "SELECT agent_id, COALESCE(SUM(actual_bytes), 0) AS finalized_bytes, COUNT(*) AS version_count "
                    "FROM knowledge_blobs "
                    "WHERE workspace_id = $1 AND state = 'finalized' AND agent_id = ANY($2::uuid[]) "
                    "GROUP BY agent_id",
                    workspace_id,
                    readable_agent_ids,
                )
                by_agent = [
                    AgentStorageSummary(
                        agent_id=r["agent_id"],
                        finalized_bytes=int(r["finalized_bytes"]),
                        version_count=int(r["version_count"]),
                    )
                    for r in rows
                ]
            return WorkspaceStorageSummary(
                used_bytes=used_bytes, quota_bytes=quota_bytes, finalized_bytes=finalized_bytes, by_agent=by_agent
            )
        finally:
            await self.pool.release(connection)

    async def enqueue_blob_reconcile(
        self, *, requested_by: uuid.UUID, queue: str, max_attempts: int, workspace_id: uuid.UUID | None
    ) -> uuid.UUID | None:
        connection = await self.pool.acquire()
        try:
            job_id = uuid.uuid4()
            # TASK-0011 (g) fix (EXP-0012 class): persisted in the pre-existing `progress`
            # jsonb column — `{"workspace_id": "<uuid>"}` when scoped, `{}` for a genuine
            # every-workspace sweep — so the claiming dispatch can read the scope back off
            # the row itself (ClaimedJob.job.progress), the only place a `blob_reconcile`
            # row (source_id always NULL) can carry one.
            progress = {"workspace_id": str(workspace_id)} if workspace_id is not None else {}
            # Targetless ON CONFLICT DO NOTHING: the arbiter is
            # ux_ingestion_jobs_one_open_reconcile, a PARTIAL EXPRESSION
            # index (`((kind))` WHERE kind='blob_reconcile' AND status IN
            # ('queued','running')) — matching an explicit conflict target
            # to that shape is finicky, and targetless catches the
            # violation the same way this module's other ON CONFLICT ...
            # DO NOTHING sites do.
            row = await connection.fetchrow(
                "INSERT INTO ingestion_jobs "
                "(id, source_id, source_version_id, status, kind, attempt, max_attempts, queue, requested_by, "
                "progress) "
                "VALUES ($1, NULL, NULL, 'queued', 'blob_reconcile', 1, $2, $3, $4, $5::jsonb) "
                "ON CONFLICT DO NOTHING RETURNING id",
                job_id,
                max_attempts,
                queue,
                requested_by,
                json.dumps(progress),
            )
            return row["id"] if row is not None else None
        finally:
            await self.pool.release(connection)

    async def list_stale_unfinalized_blobs(
        self, *, older_than_seconds: int, limit: int, now: datetime, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]:
        connection = await self.pool.acquire()
        try:
            if workspace_id is None:
                rows = await connection.fetch(
                    f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs "
                    "WHERE state IN ('reserved', 'written') "
                    "AND created_at < $1::timestamptz - make_interval(secs => $2::double precision) "
                    "ORDER BY created_at LIMIT $3",
                    now,
                    older_than_seconds,
                    limit,
                )
            else:
                rows = await connection.fetch(
                    f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs "
                    "WHERE state IN ('reserved', 'written') "
                    "AND created_at < $1::timestamptz - make_interval(secs => $2::double precision) "
                    "AND workspace_id = $3 "
                    "ORDER BY created_at LIMIT $4",
                    now,
                    older_than_seconds,
                    workspace_id,
                    limit,
                )
            return [_blob_row(r) for r in rows]
        finally:
            await self.pool.release(connection)

    async def list_finalized_blobs(
        self, *, limit: int, after_id: uuid.UUID | None, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]:
        connection = await self.pool.acquire()
        try:
            if workspace_id is None:
                if after_id is None:
                    rows = await connection.fetch(
                        f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs WHERE state = 'finalized' "
                        "ORDER BY id LIMIT $1",
                        limit,
                    )
                else:
                    rows = await connection.fetch(
                        f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs "
                        "WHERE state = 'finalized' AND id > $1 ORDER BY id LIMIT $2",
                        after_id,
                        limit,
                    )
            else:
                if after_id is None:
                    rows = await connection.fetch(
                        f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs "
                        "WHERE state = 'finalized' AND workspace_id = $1 ORDER BY id LIMIT $2",
                        workspace_id,
                        limit,
                    )
                else:
                    rows = await connection.fetch(
                        f"SELECT {_BLOB_COLUMNS} FROM knowledge_blobs "
                        "WHERE state = 'finalized' AND workspace_id = $1 AND id > $2 ORDER BY id LIMIT $3",
                        workspace_id,
                        after_id,
                        limit,
                    )
            return [_blob_row(r) for r in rows]
        finally:
            await self.pool.release(connection)

    async def mark_blob_deleted_and_release(self, blob_id: uuid.UUID) -> bool:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                row = await connection.fetchrow(
                    "SELECT workspace_id, expected_bytes, state FROM knowledge_blobs WHERE id = $1 FOR UPDATE",
                    blob_id,
                )
                if row is None or row["state"] not in ("reserved", "written"):
                    return False
                await connection.execute("UPDATE knowledge_blobs SET state = 'deleted' WHERE id = $1", blob_id)
                await connection.execute(
                    "UPDATE workspace_storage SET used_bytes = used_bytes - $1, updated_at = now() "
                    "WHERE workspace_id = $2",
                    row["expected_bytes"],
                    row["workspace_id"],
                )
            return True
        finally:
            await self.pool.release(connection)

    async def mark_blob_orphaned(self, blob_id: uuid.UUID) -> bool:
        connection = await self.pool.acquire()
        try:
            result = await connection.execute(
                "UPDATE knowledge_blobs SET state = 'orphaned' WHERE id = $1 AND state = 'finalized'", blob_id
            )
            return result != "UPDATE 0"
        finally:
            await self.pool.release(connection)

    # ------------------------------------------------------------------
    # TASK-0016.3 (§16.5). Appended — see the Protocol declaration above
    # for why this lives at the end of the class rather than beside
    # `create_ingestion_job`, whose body it deliberately mirrors rather
    # than modifies.
    # ------------------------------------------------------------------

    async def enqueue_bulk_train(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
        max_attempts: int,
        queue: str,
    ) -> IngestionJobRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                source = await connection.fetchrow(
                    "SELECT active_version_id, disabled_at FROM knowledge_sources "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND id = $3 FOR UPDATE",
                    workspace_id,
                    agent_id,
                    source_id,
                )
                if source is None:
                    raise SourceNotFoundError(str(source_id))
                if source["disabled_at"] is not None:
                    raise SourceDisabledError(str(source_id))

                existing_job = await connection.fetchrow(
                    "SELECT id, status, kind FROM ingestion_jobs WHERE source_id = $1 "
                    "AND status IN ('queued', 'running') FOR UPDATE",
                    source_id,
                )
                # Identical to `create_ingestion_job`'s two refusals, and
                # identical for the same reasons: the open-job index is
                # kind-blind (migration 0010), so a `running` row of any
                # kind and an open `rescan`/`source_sync` row both block,
                # while a queued `train` row is superseded below (§13.5:
                # "Neither kind ever supersedes the other").
                if existing_job is not None and existing_job["status"] == "running":
                    raise IngestionJobConflictError(str(source_id))
                if existing_job is not None and existing_job["kind"] != "train":
                    raise IngestionJobConflictError(str(source_id))

                latest_version_id = await connection.fetchval(
                    "SELECT id FROM knowledge_source_versions WHERE source_id = $1 "
                    "ORDER BY version DESC LIMIT 1",
                    source_id,
                )
                assert latest_version_id is not None, (
                    "a source always has at least one version once created (§1)"
                )

                job_id = uuid.uuid4()
                # §11.4: supersede-then-insert, not insert-then-supersede
                # — the partial unique index allows only ONE open row per
                # source at any instant, so the old `queued` row is marked
                # terminal (status flip only) BEFORE the new row exists,
                # and `superseded_by` is set in a third statement once
                # there is a committed row for its FK to point at.
                if existing_job is not None:
                    await connection.execute(
                        "UPDATE ingestion_jobs SET status = 'superseded', finished_at = now() "
                        "WHERE id = $1 AND status = 'queued'",
                        existing_job["id"],
                    )
                await connection.execute(
                    "INSERT INTO ingestion_jobs "
                    "(id, source_id, source_version_id, status, kind, requested_by, request_id, "
                    "attempt, max_attempts, inject_failure, queue) "
                    "VALUES ($1, $2, $3, 'queued', 'train', $4, $5, 1, $6, false, $7)",
                    job_id,
                    source_id,
                    latest_version_id,
                    actor_user_id,
                    request_id,
                    max_attempts,
                    queue,
                )
                if existing_job is not None:
                    await connection.execute(
                        "UPDATE ingestion_jobs SET superseded_by = $1 WHERE id = $2",
                        job_id,
                        existing_job["id"],
                    )
                # Inside the transaction, deliberately, and only now that
                # the row is certain: the audit row and the enqueue
                # succeed or fail as one unit. `resource_id` is the
                # SOURCE, not the job — "who asked for this source to be
                # retrained" is the question the trail has to answer, and
                # `after` carries the job id for anyone following the
                # other direction.
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="knowledge_source.train_requested",
                    resource_type="knowledge_source",
                    resource_id=source_id,
                    request_id=request_id,
                    reason=reason,
                    after={"job_id": str(job_id)},
                )
                row = await connection.fetchrow(
                    f"SELECT {_JOB_COLUMNS} FROM ingestion_jobs WHERE id = $1", job_id
                )
            assert row is not None
            return _job_row(row)
        finally:
            await self.pool.release(connection)

    # ------------------------------------------------------------------
    # Harness batch unit [P-E2E]. Appended — see the Protocol declaration.
    # ------------------------------------------------------------------

    async def prune_sources_by_title_suffix(
        self,
        *,
        title_suffix: str,
        workspace_id: uuid.UUID | None,
        delete_objects: Callable[[Sequence[str]], Awaitable[None]],
    ) -> PruneResult:
        if not title_suffix.strip():
            raise ValueError("title_suffix must not be blank: a blank suffix matches every title")
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # `right(title, length($1)) = $1`, not LIKE — no pattern
                # escaping, and a run id is never user text anyway.
                if workspace_id is None:
                    sources = await connection.fetch(
                        "SELECT id, workspace_id FROM knowledge_sources "
                        "WHERE right(title, length($1)) = $1 ORDER BY id FOR UPDATE",
                        title_suffix,
                    )
                else:
                    sources = await connection.fetch(
                        "SELECT id, workspace_id FROM knowledge_sources "
                        "WHERE workspace_id = $2 AND right(title, length($1)) = $1 ORDER BY id FOR UPDATE",
                        title_suffix,
                        workspace_id,
                    )
                source_ids = [record["id"] for record in sources]
                if not source_ids:
                    return PruneResult(source_ids=(), blob_keys=(), released_bytes_by_workspace={})
                versions = await connection.fetch(
                    "SELECT id, blob_id FROM knowledge_source_versions WHERE source_id = ANY($1::uuid[])",
                    source_ids,
                )
                version_ids = [record["id"] for record in versions]
                referenced_blob_ids = [record["blob_id"] for record in versions if record["blob_id"] is not None]
                # Both directions of the cycle: a blob finalized onto one of
                # these versions, and a blob one of these versions points at.
                blobs = await connection.fetch(
                    "SELECT id, workspace_id, key, expected_bytes, actual_bytes, state FROM knowledge_blobs "
                    "WHERE source_version_id = ANY($1::uuid[]) OR id = ANY($2::uuid[]) ORDER BY id FOR UPDATE",
                    version_ids,
                    referenced_blob_ids,
                )
                released: dict[uuid.UUID, int] = {}
                for blob in blobs:
                    held = blob_accounted_bytes(blob["state"], blob["expected_bytes"], blob["actual_bytes"])
                    released[blob["workspace_id"]] = released.get(blob["workspace_id"], 0) + held
                blob_ids = [blob["id"] for blob in blobs]
                await connection.execute(
                    "UPDATE knowledge_blobs SET source_version_id = NULL WHERE id = ANY($1::uuid[])", blob_ids
                )
                await connection.execute("DELETE FROM knowledge_sources WHERE id = ANY($1::uuid[])", source_ids)
                await connection.execute("DELETE FROM knowledge_blobs WHERE id = ANY($1::uuid[])", blob_ids)
                for released_workspace_id, released_bytes in released.items():
                    if released_bytes:
                        # Plain subtraction, like mark_blob_deleted_and_release:
                        # the CHECK (used_bytes >= 0) surfaces accounting drift
                        # instead of a clamp hiding it.
                        await connection.execute(
                            "UPDATE workspace_storage SET used_bytes = used_bytes - $1, updated_at = now() "
                            "WHERE workspace_id = $2",
                            released_bytes,
                            released_workspace_id,
                        )
                keys = tuple(blob["key"] for blob in blobs)
                # Issued LAST, immediately before commit — a raise here rolls
                # back every ledger write above (finalize's `rename` shape).
                await delete_objects(keys)
            return PruneResult(
                source_ids=tuple(source_ids), blob_keys=keys, released_bytes_by_workspace=released
            )
        finally:
            await self.pool.release(connection)
