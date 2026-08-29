"""Dataclasses for the Dark Factory control plane (design.md §2).

Every value the control plane displays is one of three kinds — `claim` (what
a record says), `observed` (what git/the filesystem says right now), or
`verified` (what `tools.harness.check.run_all(write=False)` reported) — and
anything derivable from none of those is an `Unavailable`, which carries the
reason it could not be determined. There is deliberately no `None`-means-zero
and no default-empty-string anywhere in this module: a missing test count
renders as "unavailable — <why>", never as 0.

Nothing here reads the filesystem or runs a subprocess; see `ledger.py`,
`gitview.py` and `derive.py` for that.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Union


class Provenance(str, Enum):
    """design.md §0: the three kinds of knowledge, plus the honest fourth."""

    CLAIM = "claim"
    OBSERVED = "observed"
    VERIFIED = "verified"
    UNAVAILABLE = "unavailable"


class TaskState(str, Enum):
    """design.md §3. ABANDONED is terminal and comes from the ledger itself."""

    PLANNED = "PLANNED"
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    BLOCKED = "BLOCKED"
    VERIFYING = "VERIFYING"
    AUDITING = "AUDITING"
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    STALE = "STALE"
    NEEDS_HUMAN = "NEEDS_HUMAN"
    SHIPPED = "SHIPPED"
    ABANDONED = "ABANDONED"


class FailureClass(str, Enum):
    """design.md §4."""

    TEST = "TEST"
    VERIFICATION = "VERIFICATION"
    CODE = "CODE"
    ENVIRONMENT = "ENVIRONMENT"
    INFRASTRUCTURE = "INFRASTRUCTURE"
    PROVENANCE = "PROVENANCE"
    UNKNOWN = "UNKNOWN"


class Confidence(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True)
class Unavailable:
    """A value the control plane could not determine, with the reason why.

    Rendered as `unavailable — <reason>`; serialized as
    `{"unavailable": "<reason>"}`. Never substitute a default for one of
    these: the whole point of design.md §0 is that an unknown is displayed
    as unknown rather than invented (§15, §25).
    """

    reason: str

    def __str__(self) -> str:
        return f"unavailable — {self.reason}"


# A value that may not be knowable. Callers must narrow with isinstance.
MaybeStr = Union[str, Unavailable]
MaybeInt = Union[int, Unavailable]


@dataclass(frozen=True)
class FailureClassification:
    """design.md §4 — why a gate is not green, and how sure we are.

    `test_executed` is the field that keeps "the test failed" and "the test
    did not run" apart; `artifact_available` is False when a browser gate
    named evidence artifacts that are no longer on disk (the directory is
    gitignored, so it vanishes with the checkout).
    """

    failure_class: FailureClass
    confidence: Confidence
    note: str
    reason_code: str | None = None
    test_executed: bool | None = None
    artifact_available: bool | None = None


@dataclass(frozen=True)
class TestCounts:
    """Counts parsed out of a gate's (truncated) `evidence` text.

    `available is False` means nothing parseable was found, and every count
    is `None` — a control-plane limitation, not a run of zero tests.
    """

    available: bool
    reason: str
    sources: tuple[str, ...] = ()
    passed: int | None = None
    failed: int | None = None
    skipped: int | None = None
    errors: int | None = None
    discovered: int | None = None


@dataclass(frozen=True)
class GateObservation:
    """design.md §2 — one gate block, merged claim + observation."""

    name: str
    required: bool
    status_claim: str | None
    provenance_complete: bool
    missing_fields: tuple[str, ...]
    fresh: bool | None
    freshness_reason: str
    offending_commit: str | None
    offending_path: str | None
    diff_sha256_matches: bool | None
    diff_sha256_reason: str
    reason_code: str | None
    ran_at: MaybeStr
    reviewer: MaybeStr
    implementer: MaybeStr
    base_sha: MaybeStr
    head_sha: MaybeStr
    evidence_excerpt: MaybeStr
    evidence_artifacts: dict[str, Any] | None
    tests: TestCounts
    failure: FailureClassification | None = None

    @property
    def claimed_pass(self) -> bool:
        return self.status_claim == "pass"

    @property
    def valid_pass(self) -> bool:
        """`pass(g)` in design.md §3: claim pass AND provenance complete."""
        return self.claimed_pass and self.provenance_complete

    @property
    def fresh_pass(self) -> bool:
        """`pass(g) ∧ fresh(g)`."""
        return self.valid_pass and self.fresh is True


@dataclass(frozen=True)
class EvidenceItem:
    """design.md §12."""

    claim: str
    kind: str
    provenance: Provenance
    source: str
    proof: MaybeStr
    proof_exists: bool | None = None
    disposition: MaybeStr = Unavailable("not recorded")
    required_by: MaybeStr = Unavailable("not recorded")
    verified_sha: MaybeStr = Unavailable("not recorded")
    timestamp: MaybeStr = Unavailable("not recorded")
    task_id: MaybeStr = Unavailable("not recorded")


@dataclass(frozen=True)
class RiskSummary:
    """The parts of a `TASK-NNNN.risk.yaml` the dashboard shows."""

    present: bool
    surfaces: int = 0
    production_impacting: bool | None = None
    blocking_claims: int = 0
    accepted_risk_claims: int = 0
    deferred_claims: int = 0
    verified_claims: int = 0


@dataclass(frozen=True)
class AnalysisSummary:
    """The parts of a `TASK-NNNN.analysis.yaml` the dashboard shows."""

    present: bool
    tier: MaybeStr = Unavailable("no analysis record")
    kind: MaybeStr = Unavailable("no analysis record")
    attested: bool | None = None
    attestation_reviewer: MaybeStr = Unavailable("no analysis record")
    attestation_head_sha: MaybeStr = Unavailable("no analysis record")


@dataclass(frozen=True)
class Task:
    """design.md §2."""

    task_id: str
    project_id: str
    title: MaybeStr
    objective: MaybeStr
    phase: MaybeStr
    status_claim: MaybeStr
    status_derived: TaskState
    derived_reason: str
    assigned_agent: MaybeStr
    created_at: MaybeStr
    updated_at: MaybeStr
    started_at: MaybeStr
    completed_at: MaybeStr
    current_commit: MaybeStr
    verified_commit: MaybeStr
    last_activity: MaybeStr
    blocking_reason: MaybeStr
    gates: tuple[GateObservation, ...]
    risk: RiskSummary
    analysis: AnalysisSummary
    reconciliation_present: bool
    commits: tuple[str, ...] = ()
    regate_count: MaybeInt = Unavailable("no ledger history read")
    failure: FailureClassification | None = None
    offending_commit: str | None = None
    offending_path: str | None = None
    affected_gates: tuple[str, ...] = ()
    blocking_findings: tuple[str, ...] = ()
    source_worktree: MaybeStr = Unavailable("task record is in the main checkout")
    branch: MaybeStr = Unavailable("no worktree recorded for this task")
    subtasks: tuple["SubtaskView", ...] = ()
    stalled: bool = False
    stalled_for: MaybeStr = Unavailable("not stalled")
    record_uncommitted: bool = False
    record_uncommitted_note: MaybeStr = Unavailable("record is committed")


@dataclass(frozen=True)
class SubtaskView:
    """One row of a `TASK-DDDD.subtasks.yaml` sidecar, claim plus observed
    facts (docs/controlplane/subtasks.md). The harness never reads this file
    — it is a control-plane-only convention."""

    subtask_id: str
    title: MaybeStr
    agent: MaybeStr
    model: MaybeStr
    status_claim: MaybeStr
    blocking_reason: MaybeStr
    commits: tuple[str, ...]
    commits_resolve: bool | Unavailable
    last_commit_at: MaybeStr
    owned_paths: tuple[str, ...]
    within_owned_paths: bool | Unavailable
    offending_paths: tuple[str, ...] = ()
    blocking_reason_plain: MaybeStr = Unavailable("not recorded in the subtasks sidecar")
    summary_plain: MaybeStr = Unavailable("not recorded in the subtasks sidecar")
    updated_at: MaybeStr = Unavailable("not recorded in the subtasks sidecar")
    stalled: bool = False
    stalled_for: MaybeStr = Unavailable("not stalled")


@dataclass(frozen=True)
class WorktreeStatus:
    """One configured `worktrees:` entry, and whether it was readable."""

    path: str
    branch: str
    available: bool
    reason: MaybeStr = Unavailable("worktree present and readable")


@dataclass(frozen=True)
class Agent:
    """design.md §2 — identity and role only; v1 has no agent telemetry.

    Keyed by (project_id, agent_id): the same id appearing in two projects is
    two agents, because nothing in the ledger makes them the same process.
    """

    agent_id: str
    project_id: str
    task_ids: tuple[str, ...]
    roles: tuple[str, ...]
    model: Unavailable = Unavailable("no agent telemetry in v1")
    status: Unavailable = Unavailable("no agent telemetry in v1")
    current_objective: Unavailable = Unavailable("no agent telemetry in v1")
    current_tool: Unavailable = Unavailable("no agent telemetry in v1")
    current_file: Unavailable = Unavailable("no agent telemetry in v1")
    parent_agent: Unavailable = Unavailable("no agent telemetry in v1")
    started_at: MaybeStr = Unavailable("no agent telemetry in v1")
    last_activity: MaybeStr = Unavailable("no agent telemetry in v1")
    worktree: MaybeStr = Unavailable("no worktree recorded on any task")
    branch: MaybeStr = Unavailable("no worktree recorded on any task")

    @property
    def key(self) -> tuple[str, str]:
        return (self.project_id, self.agent_id)


@dataclass(frozen=True)
class Event:
    """design.md §5 — a derived (not emitted) event."""

    event_id: str
    timestamp: MaybeStr
    project_id: str
    task_id: MaybeStr
    agent_id: MaybeStr
    event_type: str
    repository: MaybeStr
    commit_sha: MaybeStr
    branch: MaybeStr
    source: str
    provenance_kind: Provenance
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Run:
    """design.md §2 — one synthetic run per task in v1."""

    run_id: str
    project_id: str
    task_id: str
    started_at: MaybeStr
    ended_at: MaybeStr
    duration_seconds: MaybeInt
    event_ids: tuple[str, ...]


@dataclass(frozen=True)
class Verification:
    """design.md §11 — the freshness panel for one task."""

    current_head: MaybeStr
    verified_sha: MaybeStr
    status: str  # FRESH | STALE | NONE | BROKEN
    reason: str
    affected_evidence: tuple[str, ...] = ()
    unaffected_evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Limitation:
    """design.md §23."""

    id: str
    title: str
    source: str  # sanctioned-exceptions | control-plane
    disposition: MaybeStr = Unavailable("not recorded")
    owner: MaybeStr = Unavailable("not recorded")
    recorded_at: MaybeStr = Unavailable("not recorded")
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class AttentionItem:
    """design.md §13 — the five questions, every one answered or unavailable."""

    task_id: MaybeStr
    project_id: str
    what_happened: str
    why_unresolvable: str
    what_was_tried: MaybeStr
    decision_required: str
    if_nothing_is_done: str
    severity: str


@dataclass(frozen=True)
class Progress:
    """design.md §3 — ledger-only, never a bare percentage."""

    completed: int
    total: int
    text: str


@dataclass(frozen=True)
class HealthMetrics:
    """design.md §26 — only what ledger+git can actually answer."""

    tasks_total: int
    tasks_stale: int
    tasks_needs_human: int
    stale_rate_text: str
    regate_counts: dict[str, MaybeInt] = field(default_factory=dict)
    human_intervention_count: int = 0
    cost: Unavailable = Unavailable(
        "Cost tracking unavailable — needs per-run token/tool telemetry (Phase B events)"
    )


@dataclass(frozen=True)
class VerifierResult:
    """design.md §6 — the cached `check.run_all(write=False)` outcome."""

    available: bool
    reason: str
    head_sha: MaybeStr = Unavailable("verifier has not run")
    ran_at: MaybeStr = Unavailable("verifier has not run")
    blocking: int = 0
    warnings: int = 0
    findings_by_record: dict[str, tuple[str, ...]] = field(default_factory=dict)
    findings: tuple[tuple[bool, str, str, str], ...] = ()


@dataclass(frozen=True)
class Project:
    """design.md §2."""

    project_id: str
    name: MaybeStr
    description: MaybeStr
    root: str
    repository: MaybeStr
    current_head: MaybeStr
    branch: MaybeStr
    default_branch: str
    worktrees: tuple[str, ...]
    status: Union[TaskState, Unavailable]
    tasks: tuple[Task, ...]
    agents: tuple[Agent, ...]
    events: tuple[Event, ...]
    runs: tuple[Run, ...]
    progress: Progress
    created_at: MaybeStr
    updated_at: MaybeStr
    limitations: tuple[Limitation, ...] = ()
    attention: tuple[AttentionItem, ...] = ()
    evidence: tuple[EvidenceItem, ...] = ()
    health: HealthMetrics | None = None
    next_planned_note: MaybeStr = Unavailable("kickoff.yaml names no next task")
    load_errors: tuple[str, ...] = ()
    worktrees_configured: tuple[WorktreeStatus, ...] = ()


@dataclass(frozen=True)
class Factory:
    """The whole snapshot. `as_of` is what every page's footer stamps."""

    as_of: str
    projects: tuple[Project, ...]
    limitations: tuple[Limitation, ...]
    verification: VerifierResult
    mode: str = "live"
    notes: tuple[str, ...] = ()


# design.md §9 — the control plane's own limitations, static, always shown.
CONTROL_PLANE_LIMITATIONS: tuple[Limitation, ...] = (
    Limitation(
        id="CP-LIM-agent-telemetry",
        title="Agent telemetry unavailable: roles and ids only, no live activity (Phase B).",
        source="control-plane",
        tags=("agents",),
    ),
    Limitation(
        id="CP-LIM-synthetic-runs",
        title=(
            "Runs are per-task synthetic; no per-execution run ids exist except the "
            "gitignored browser-evidence directories."
        ),
        source="control-plane",
        tags=("runs", "events"),
    ),
    Limitation(
        id="CP-LIM-evidence-truncated",
        title=(
            "Test counts are parsed from gate evidence truncated at 4000 chars; they may be "
            "unavailable even when the run happened."
        ),
        source="control-plane",
        tags=("evidence", "tests"),
    ),
    Limitation(
        id="CP-LIM-evidence-digest-write-only",
        title="`evidence_digest` is write-only in the harness (never recomputed) — shown as a claim.",
        source="control-plane",
        tags=("evidence", "provenance"),
    ),
    Limitation(
        id="CP-LIM-verifier-slow",
        title="The verification engine takes >120 s; its result may lag HEAD.",
        source="control-plane",
        tags=("verification",),
    ),
    Limitation(
        id="CP-LIM-no-cost",
        title="Cost tracking unavailable — needs per-run token/tool telemetry.",
        source="control-plane",
        tags=("health",),
    ),
    Limitation(
        id="CP-LIM-ci-not-on-phase-2",
        title=(
            "CI does not run on `phase-2`, and harness-check.yml references a pytest nodeid that "
            "no longer exists — no CI step currently evaluates check.py's findings."
        ),
        source="control-plane",
        tags=("ci", "verification"),
    ),
    Limitation(
        id="CP-LIM-progress-ledger-only",
        title="Progress is ledger-only; scope beyond the task ledger is unknown.",
        source="control-plane",
        tags=("progress",),
    ),
)
