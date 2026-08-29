"""State machine, failure classification and evidence parsing (design.md §3, §4).

Everything in this module is a pure function of already-gathered facts: it
takes `GateObservation`s (built in `snapshot.py` from the ledger plus git) and
returns a derived state, never touching the filesystem itself. That split is
deliberate — the derivation rules are the part most likely to be wrong, and a
pure function is the only kind that can be exhaustively unit-tested without a
fixture repository standing between the rule and the assertion.

The derived state is computed from CONDITIONS, not from the previous state
(design.md §3). The transition table exists to flag an `illegal_transition` in
the event read-model when two consecutive ledger-history states are not
connected — it is an observation about the history, never an input to the
current derivation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence, Union

from tools.controlplane.model import (
    Confidence,
    FailureClass,
    FailureClassification,
    GateObservation,
    Progress,
    TaskState,
    TestCounts,
    Unavailable,
)
from tools.harness._gate_provenance import (
    GATE_PROVENANCE_FIELDS,
    REQUIRED_GATES,
    _diff_sha256_matches,
    recorded_head_is_fresh_detailed,
)

# Re-exported so callers never re-declare which gates are required: the harness
# owns that list, and a gate the harness stops requiring must stop being
# required here in the same edit.
REQUIRED_GATE_NAMES: tuple[str, ...] = REQUIRED_GATES

AGENTIC_GATE = "agentic_loop"
BROWSER_GATE = "browser_qa"

# design.md §3.3 — a reason_code on the latest record that means the work never
# got a chance to be judged, as opposed to being judged and found wanting.
BLOCKING_REASON_CODES: frozenset[str] = frozenset(
    {"infrastructure_unavailable", "runner_unavailable", "unrelated_suite_import_failed"}
)

# design.md §3.9 — these three findings are the verifier restating the same
# staleness the STALE state already shows; promoting to NEEDS_HUMAN on them
# would make every stale task look like it needs a decision it does not.
STALENESS_EXPLAINED_FINDINGS: frozenset[str] = frozenset(
    {"gate.unprovenanced_pass", "entailment.verified", "entailment.complete"}
)


# --- transition table (design.md §3) ------------------------------------

_ANY_TO = (TaskState.NEEDS_HUMAN, TaskState.ABANDONED)

_BASE_TRANSITIONS: dict[TaskState, tuple[TaskState, ...]] = {
    TaskState.PLANNED: (TaskState.READY,),
    TaskState.READY: (TaskState.RUNNING,),
    TaskState.RUNNING: (
        TaskState.VERIFYING,
        TaskState.BLOCKED,
        TaskState.FAILED,
        TaskState.WAITING,
    ),
    TaskState.WAITING: (TaskState.RUNNING,),
    TaskState.VERIFYING: (TaskState.AUDITING, TaskState.FAILED, TaskState.BLOCKED),
    TaskState.AUDITING: (TaskState.VERIFIED, TaskState.FAILED),
    TaskState.VERIFIED: (TaskState.STALE, TaskState.SHIPPED),
    TaskState.STALE: (TaskState.VERIFYING,),
    TaskState.BLOCKED: (TaskState.RUNNING,),
    TaskState.FAILED: (TaskState.RUNNING,),
    TaskState.NEEDS_HUMAN: (TaskState.RUNNING, TaskState.VERIFYING),
    TaskState.SHIPPED: (),
    TaskState.ABANDONED: (),
}

TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    src: frozenset(dsts) | (frozenset() if src is TaskState.ABANDONED else frozenset(_ANY_TO))
    for src, dsts in _BASE_TRANSITIONS.items()
}


def transition_is_legal(src: TaskState, dst: TaskState) -> bool:
    """Is `src -> dst` a transition the design permits? Used only to flag an
    illegal transition in the event read-model (design.md §3), never to
    constrain what the current derivation may return."""
    return dst in TRANSITIONS.get(src, frozenset())


# --- failure classification (design.md §4) ------------------------------

_REASON_CODE_TABLE: dict[str, tuple[FailureClass, Confidence, bool | None, str]] = {
    "proof_failed": (FailureClass.TEST, Confidence.HIGH, True, "the test executed and failed"),
    "proof_skipped": (
        FailureClass.VERIFICATION,
        Confidence.HIGH,
        False,
        "TEST DID NOT RUN — the proof was skipped, so nothing was verified",
    ),
    "proof_not_collected": (
        FailureClass.VERIFICATION,
        Confidence.HIGH,
        False,
        "TEST DID NOT RUN — the proof command collected zero tests",
    ),
    "proof_too_broad": (
        FailureClass.VERIFICATION,
        Confidence.HIGH,
        None,
        "the proof's shape was refused as too broad to be evidence for the claim",
    ),
    "proof_import_failed": (
        FailureClass.CODE,
        Confidence.MEDIUM,
        False,
        "the proof's own module failed to import",
    ),
    "unrelated_suite_import_failed": (
        FailureClass.ENVIRONMENT,
        Confidence.HIGH,
        False,
        "collection contamination: an unrelated suite failed to import — not a test failure",
    ),
    "runner_unavailable": (
        FailureClass.INFRASTRUCTURE,
        Confidence.HIGH,
        False,
        "the test runner itself was unavailable",
    ),
    "infrastructure_unavailable": (
        FailureClass.INFRASTRUCTURE,
        Confidence.HIGH,
        False,
        "required infrastructure was unavailable",
    ),
    "runner_error": (
        FailureClass.UNKNOWN,
        Confidence.LOW,
        None,
        "the runner errored in a way it could not classify",
    ),
    "proof_file_missing": (
        FailureClass.PROVENANCE,
        Confidence.HIGH,
        False,
        "the proof file named by the record does not exist",
    ),
}

_PASSING_REASON_CODES: frozenset[str] = frozenset({"proof_passed"})


def classify_failure(
    *,
    gate_name: str,
    reason_code: str | None = None,
    stale: bool = False,
    diff_sha256_mismatch: bool = False,
    gate_failed: bool = False,
    evidence_artifacts: dict[str, Any] | None = None,
    artifact_present: bool | None = None,
) -> FailureClassification | None:
    """design.md §4. Returns None when there is nothing to classify.

    Order matters: a recomputed-diff mismatch is a provenance failure whatever
    else is true of the gate, and a named reason_code beats the generic
    "it says fail" fallback. Staleness is deliberately classified as
    VERIFICATION, never TEST — stale evidence is not a failing test, it is
    evidence that is no longer bound to HEAD.
    """
    if diff_sha256_mismatch:
        return FailureClassification(
            failure_class=FailureClass.PROVENANCE,
            confidence=Confidence.HIGH,
            note=(
                "recorded diff_sha256 does not match a recomputation of "
                "`git diff base_sha..head_sha` — the reviewed content is not what is on record"
            ),
            reason_code=reason_code,
        )

    if reason_code is not None and reason_code not in _PASSING_REASON_CODES:
        entry = _REASON_CODE_TABLE.get(reason_code)
        if entry is None:
            return FailureClassification(
                failure_class=FailureClass.UNKNOWN,
                confidence=Confidence.LOW,
                note=f"reason_code {reason_code!r} is not in the classification table",
                reason_code=reason_code,
            )
        klass, confidence, executed, note = entry
        return FailureClassification(
            failure_class=klass,
            confidence=confidence,
            note=note,
            reason_code=reason_code,
            test_executed=executed,
        )

    if stale:
        return FailureClassification(
            failure_class=FailureClass.VERIFICATION,
            confidence=Confidence.HIGH,
            note=(
                "gate evidence is stale: it is no longer bound to current HEAD. "
                "This is not a failure of the code."
            ),
            reason_code=reason_code,
        )

    if gate_failed:
        if gate_name == BROWSER_GATE and evidence_artifacts:
            return FailureClassification(
                failure_class=FailureClass.TEST,
                confidence=Confidence.MEDIUM,
                note=(
                    "browser gate failed with evidence artifacts recorded; the artifact "
                    "directory is gitignored and may no longer exist"
                ),
                reason_code=reason_code,
                test_executed=True,
                artifact_available=artifact_present,
            )
        return FailureClassification(
            failure_class=FailureClass.UNKNOWN,
            confidence=Confidence.LOW,
            note=f"{gate_name} records a failure with no reason_code",
            reason_code=reason_code,
        )

    return None


# --- evidence parsing (design.md §7 "tests summary") --------------------

_VITEST_LINE = re.compile(r"^\s*Tests\s+(?P<body>.+)$")
_COUNT_TOKEN = re.compile(r"(\d+)\s+(passed|failed|skipped|errors?)\b")
_VITEST_TOTAL = re.compile(r"\((\d+)\)\s*$")
# A pytest/Playwright summary either states an elapsed time (`... in 78.52s`,
# `12 passed (34.5s)`) or is a bare leading count. Requiring one of those keeps
# incidental prose containing "3 passed" out of the totals.
_SUMMARY_ELAPSED = re.compile(r"\bin \d+(\.\d+)?s\b|\(\d+(\.\d+)?(ms|s|m)\)")
_SUMMARY_LEADING = re.compile(r"^\s*\d+\s+(passed|failed|skipped|errors?)\b")


def parse_test_counts(evidence: str | None, *, gate_name: str) -> TestCounts:
    """Parse test counts out of a gate's `evidence` text.

    Unparseable evidence yields `available=False` with every count `None` —
    never zeros. The evidence is truncated by the harness at 4000 chars, so
    "unavailable" here means "the control plane could not read it", not "no
    tests ran"; the reason string says so.
    """
    if not evidence:
        return TestCounts(available=False, reason="no evidence text recorded on this gate")

    runner = "playwright" if gate_name == BROWSER_GATE else "pytest"
    sources: list[str] = []
    passed = failed = skipped = errors = 0
    discovered_explicit: int | None = None
    matched = False

    for line in evidence.splitlines():
        vitest = _VITEST_LINE.match(line)
        if vitest is not None:
            body = vitest.group("body")
            hits = _COUNT_TOKEN.findall(body)
            if not hits:
                continue
            matched = True
            if "vitest" not in sources:
                sources.append("vitest")
            for number, word in hits:
                passed, failed, skipped, errors = _accumulate(
                    word, int(number), passed, failed, skipped, errors
                )
            total = _VITEST_TOTAL.search(body)
            if total is not None:
                discovered_explicit = (discovered_explicit or 0) + int(total.group(1))
            continue

        hits = _COUNT_TOKEN.findall(line)
        if not hits:
            continue
        if not (_SUMMARY_ELAPSED.search(line) or _SUMMARY_LEADING.match(line)):
            continue
        matched = True
        if runner not in sources:
            sources.append(runner)
        for number, word in hits:
            passed, failed, skipped, errors = _accumulate(
                word, int(number), passed, failed, skipped, errors
            )

    if not matched:
        return TestCounts(
            available=False,
            reason="no pytest/vitest/playwright summary line found in the recorded evidence",
        )

    derived_total = passed + failed + skipped + errors
    return TestCounts(
        available=True,
        reason="",
        sources=tuple(sources),
        passed=passed,
        failed=failed,
        skipped=skipped,
        errors=errors,
        discovered=discovered_explicit if discovered_explicit is not None else derived_total,
    )


def _accumulate(
    word: str, number: int, passed: int, failed: int, skipped: int, errors: int
) -> tuple[int, int, int, int]:
    if word == "passed":
        return passed + number, failed, skipped, errors
    if word == "failed":
        return passed, failed + number, skipped, errors
    if word == "skipped":
        return passed, failed, skipped + number, errors
    return passed, failed, skipped, errors + number


# --- timestamps ---------------------------------------------------------


def parse_timestamp(value: str | None) -> datetime | None:
    """Parse any timestamp shape the ledger and git produce into aware UTC.

    Three shapes coexist in this repo: `2026-08-29T09:56:08.002324+00:00`
    (gate `ran_at`), `2026-08-29T05:18:00Z` (task `created_at`), and git's
    strict ISO with a numeric offset. A naive datetime slipping into a `max()`
    beside an aware one raises, so everything is normalized here or reported
    unparseable — never guessed.
    """
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def latest_timestamp(values: Iterable[str | None]) -> str | Unavailable:
    """The newest parseable timestamp, normalized to UTC ISO-8601."""
    parsed = [(p, v) for v in values if (p := parse_timestamp(v)) is not None]
    if not parsed:
        return Unavailable("no parseable timestamp among the recorded values")
    return max(parsed, key=lambda pair: pair[0])[1] or Unavailable("empty timestamp")


# --- gate observation (design.md §2) ------------------------------------

_EVIDENCE_EXCERPT_CHARS = 400


def observe_gate(
    *,
    name: str,
    raw: Mapping[str, Any] | None,
    required: bool,
    current_head: str | None,
    repo_root: Path,
) -> GateObservation:
    """Merge one gate block's CLAIM with what git can OBSERVE about it now.

    Freshness and the diff-hash recomputation both come from
    `tools.harness._gate_provenance` rather than being reimplemented here:
    two independent notions of "valid pass" is the exact defect class that
    module was created to close, and a dashboard that disagreed with the gate
    it is displaying would be worse than no dashboard.
    """
    if raw is None:
        return GateObservation(
            name=name,
            required=required,
            status_claim=None,
            provenance_complete=False,
            missing_fields=GATE_PROVENANCE_FIELDS,
            fresh=None,
            freshness_reason="no gate block recorded",
            offending_commit=None,
            offending_path=None,
            diff_sha256_matches=None,
            diff_sha256_reason="",
            reason_code=None,
            ran_at=Unavailable("no gate block recorded"),
            reviewer=Unavailable("no gate block recorded"),
            implementer=Unavailable("no gate block recorded"),
            base_sha=Unavailable("no gate block recorded"),
            head_sha=Unavailable("no gate block recorded"),
            evidence_excerpt=Unavailable("no gate block recorded"),
            evidence_artifacts=None,
            tests=parse_test_counts(None, gate_name=name),
        )

    status = raw.get("status")
    status_claim = str(status) if status is not None else None
    missing = tuple(f for f in GATE_PROVENANCE_FIELDS if raw.get(f) in (None, ""))
    recorded_head = raw.get("head_sha")
    head_text = str(recorded_head) if recorded_head else None

    freshness = recorded_head_is_fresh_detailed(head_text, current_head, repo_root)
    fresh: bool | None = freshness.fresh if head_text else None
    offending = freshness.offending if head_text else None

    diff_matches: bool | None = None
    diff_reason = ""
    if name == AGENTIC_GATE and raw.get("diff_sha256"):
        diff_matches, diff_reason = _diff_sha256_matches(dict(raw), repo_root)

    artifacts = raw.get("evidence_artifacts")
    artifacts_dict = artifacts if isinstance(artifacts, dict) else None
    artifact_present: bool | None = None
    if artifacts_dict and artifacts_dict.get("path"):
        artifact_present = (repo_root / str(artifacts_dict["path"])).exists()

    evidence = raw.get("evidence")
    evidence_text = str(evidence) if evidence else None

    observation = GateObservation(
        name=name,
        required=required,
        status_claim=status_claim,
        provenance_complete=not missing,
        missing_fields=missing,
        fresh=fresh,
        freshness_reason=freshness.reason,
        offending_commit=offending[0] if offending else None,
        offending_path=offending[1] if offending else None,
        diff_sha256_matches=diff_matches,
        diff_sha256_reason=diff_reason,
        reason_code=str(raw["reason_code"]) if raw.get("reason_code") else None,
        ran_at=_maybe(raw.get("ran_at"), "gate records no `ran_at`"),
        reviewer=_maybe(raw.get("reviewer"), "gate records no reviewer"),
        implementer=_maybe(raw.get("implementer"), "gate records no implementer"),
        base_sha=_maybe(raw.get("base_sha"), "gate records no base_sha"),
        head_sha=_maybe(raw.get("head_sha"), "gate records no head_sha"),
        evidence_excerpt=_maybe(
            evidence_text[:_EVIDENCE_EXCERPT_CHARS] if evidence_text else None,
            "gate records no evidence text",
        ),
        evidence_artifacts=artifacts_dict,
        tests=parse_test_counts(evidence_text, gate_name=name),
    )

    failure = classify_failure(
        gate_name=name,
        reason_code=observation.reason_code,
        stale=observation.claimed_pass and fresh is False,
        diff_sha256_mismatch=diff_matches is False,
        gate_failed=status_claim == "fail",
        evidence_artifacts=artifacts_dict,
        artifact_present=artifact_present,
    )
    return replace(observation, failure=failure)


def _maybe(value: Any, reason: str) -> Union[str, Unavailable]:
    if value in (None, ""):
        return Unavailable(reason)
    return str(value)


# --- the state machine (design.md §3) -----------------------------------


@dataclass(frozen=True)
class DerivedState:
    """What the derivation concluded, and every fact it concluded it from."""

    state: TaskState
    reason: str
    failure: FailureClassification | None = None
    offending_commit: str | None = None
    offending_path: str | None = None
    affected_gates: tuple[GateObservation, ...] = ()
    blocking_findings: tuple[str, ...] = field(default_factory=tuple)


def derive_task_state(
    *,
    status_claim: str | None,
    gates: Sequence[GateObservation],
    commits_reachable_from_default_branch: bool | None = None,
    blocking_findings: Sequence[str] = (),
) -> DerivedState:
    """design.md §3, derivation order, first match wins.

    `commits_reachable_from_default_branch` is tri-state on purpose: None means
    the default branch could not be resolved (a fixture repo, or a branch that
    exists only on the remote), which must render as "not observed to be
    shipped", never as shipped and never as a crash.
    """
    required = [g for g in gates if g.required]

    # 1 / 2 — terminal and pre-execution claims come straight off the record.
    if status_claim == "abandoned":
        return DerivedState(TaskState.ABANDONED, "ledger status is `abandoned` (terminal)")
    if status_claim == "proposed":
        return DerivedState(TaskState.PLANNED, "ledger status is `proposed`")
    if status_claim == "retrieved":
        return DerivedState(TaskState.READY, "ledger status is `retrieved`")

    # 3 — the work never got judged: infrastructure, runner, or a contaminated
    # collection. Must never render as a failing test.
    for gate in required:
        if gate.reason_code in BLOCKING_REASON_CODES:
            failure = classify_failure(gate_name=gate.name, reason_code=gate.reason_code)
            return DerivedState(
                TaskState.BLOCKED,
                f"{gate.name} recorded reason_code `{gate.reason_code}` — the gate could not run",
                failure=failure,
                affected_gates=(gate,),
            )

    # 4 — a gate that ran and said fail.
    for gate in required:
        if gate.status_claim == "fail":
            failure = classify_failure(
                gate_name=gate.name,
                reason_code=gate.reason_code,
                gate_failed=True,
                evidence_artifacts=gate.evidence_artifacts,
            )
            return DerivedState(
                TaskState.FAILED,
                f"{gate.name} recorded `fail`",
                failure=failure,
                affected_gates=(gate,),
            )

    # 5 — a recorded agentic verdict whose diff no longer hashes to the record.
    for gate in required:
        if gate.name == AGENTIC_GATE and gate.claimed_pass and gate.diff_sha256_matches is False:
            failure = classify_failure(gate_name=gate.name, diff_sha256_mismatch=True)
            return DerivedState(
                TaskState.FAILED,
                f"agentic_loop claims pass but diff_sha256 does not recompute: {gate.diff_sha256_reason}",
                failure=failure,
                affected_gates=(gate,),
            )

    # 6 — in flight. WAITING is deliberately never inferred: nothing the
    # control plane can read distinguishes "waiting" from "running slowly".
    if status_claim == "in-progress":
        return DerivedState(
            TaskState.RUNNING,
            "ledger status is `in-progress` (WAITING is not observable in v1)",
        )

    # 7 — gate commands ran, verdict not yet complete.
    if status_claim == "gated":
        non_agentic = [g for g in required if g.name != AGENTIC_GATE]
        agentic = [g for g in required if g.name == AGENTIC_GATE]
        others_pass = all(g.valid_pass for g in non_agentic)
        agentic_pass = all(g.valid_pass for g in agentic) and bool(agentic)
        if others_pass and not agentic_pass:
            return DerivedState(
                TaskState.AUDITING,
                "every gate but the independent agentic review is a provenance-complete pass",
            )
        return DerivedState(
            TaskState.VERIFYING,
            "status is `gated` and at least one non-review gate is not a provenance-complete pass",
        )

    # 8 — the record claims the work is done.
    if status_claim in ("verified", "complete"):
        stale_gates = tuple(g for g in required if g.valid_pass and g.fresh is not True)
        if required and all(g.fresh_pass for g in required):
            if status_claim == "complete" and commits_reachable_from_default_branch is True:
                base = DerivedState(
                    TaskState.SHIPPED,
                    "every required gate is a fresh provenance-complete pass and the commits are "
                    "reachable from the default branch",
                )
            else:
                base = DerivedState(
                    TaskState.VERIFIED,
                    "every required gate is a fresh provenance-complete pass",
                )
            return _overlay_needs_human(base, blocking_findings)

        if stale_gates:
            first = stale_gates[0]
            detail = first.freshness_reason
            if first.offending_commit and first.offending_path:
                detail = (
                    f"commit `{first.offending_commit}` touches `{first.offending_path}`, "
                    "which is not attestation-only"
                )
            base = DerivedState(
                TaskState.STALE,
                f"status is `{status_claim}` but gate evidence is no longer bound to HEAD: {detail}",
                failure=classify_failure(gate_name=first.name, stale=True),
                offending_commit=first.offending_commit,
                offending_path=first.offending_path,
                affected_gates=stale_gates,
            )
            # design.md §3.9: STALE already explains those three findings.
            return _overlay_needs_human(base, blocking_findings)

        bad = tuple(g for g in required if not g.valid_pass)
        names = ", ".join(g.name for g in bad) or "none"
        base = DerivedState(
            TaskState.NEEDS_HUMAN,
            (
                f"status is `{status_claim}` but the entailment rule is contradicted: "
                f"incomplete provenance or a non-pass on {names} — a human set or left this status"
            ),
            affected_gates=bad,
        )
        return _overlay_needs_human(base, blocking_findings)

    if status_claim is None:
        return DerivedState(
            TaskState.NEEDS_HUMAN, "the record carries no `status` field at all"
        )
    return DerivedState(
        TaskState.NEEDS_HUMAN, f"ledger status {status_claim!r} is outside the schema vocabulary"
    )


def _overlay_needs_human(
    base: DerivedState, blocking_findings: Sequence[str]
) -> DerivedState:
    """design.md §3.9 — promote to NEEDS_HUMAN on a blocking verifier finding
    that the derived state does not already explain."""
    unexplained = tuple(
        code for code in blocking_findings if code not in STALENESS_EXPLAINED_FINDINGS
    )
    if not unexplained:
        return DerivedState(
            base.state,
            base.reason,
            failure=base.failure,
            offending_commit=base.offending_commit,
            offending_path=base.offending_path,
            affected_gates=base.affected_gates,
            blocking_findings=tuple(blocking_findings),
        )
    if base.state is TaskState.NEEDS_HUMAN:
        reason = f"{base.reason}; verifier findings: {', '.join(unexplained)}"
    else:
        reason = (
            f"{base.reason} — promoted to NEEDS_HUMAN by verifier findings the derived "
            f"state does not explain: {', '.join(unexplained)}"
        )
    return DerivedState(
        TaskState.NEEDS_HUMAN,
        reason,
        failure=base.failure,
        offending_commit=base.offending_commit,
        offending_path=base.offending_path,
        affected_gates=base.affected_gates,
        blocking_findings=tuple(blocking_findings),
    )


# --- project aggregate (design.md §3 tail) ------------------------------

# Worst first. WAITING sits with RUNNING: both mean "in flight, nothing to
# decide", and the control plane cannot tell them apart anyway.
_SEVERITY_ORDER: tuple[TaskState, ...] = (
    TaskState.NEEDS_HUMAN,
    TaskState.BLOCKED,
    TaskState.FAILED,
    TaskState.STALE,
    TaskState.RUNNING,
    TaskState.WAITING,
    TaskState.VERIFYING,
    TaskState.AUDITING,
    TaskState.READY,
    TaskState.PLANNED,
)

TERMINAL_STATES: frozenset[TaskState] = frozenset(
    {TaskState.VERIFIED, TaskState.SHIPPED, TaskState.ABANDONED}
)


def project_status(states: Iterable[TaskState]) -> Union[TaskState, Unavailable]:
    """The worst non-terminal task state; if every task is terminal, the best
    terminal one. An empty ledger is `unavailable`, not "healthy"."""
    seen = list(states)
    if not seen:
        return Unavailable("no task records in this project's ledger")
    for candidate in _SEVERITY_ORDER:
        if candidate in seen:
            return candidate
    if TaskState.VERIFIED in seen:
        return TaskState.VERIFIED
    if TaskState.SHIPPED in seen:
        return TaskState.SHIPPED
    return TaskState.ABANDONED


# --- plain-language explanations (docs/controlplane, panel A3) ----------

_PLAIN_STATE_TEXT: dict[TaskState, str] = {
    TaskState.PLANNED: "Written down, not started.",
    TaskState.READY: "Ready to start.",
    TaskState.RUNNING: "Being worked on; no checks run yet.",
    TaskState.WAITING: "Being worked on; no checks run yet.",
    TaskState.VERIFYING: "Checks are running.",
    TaskState.AUDITING: "A reviewer is looking at it.",
    TaskState.VERIFIED: "All checks passed on the current code.",
    TaskState.STALE: (
        "Checks passed earlier, but files changed afterwards, so the checks "
        "must run again before we trust it."
    ),
    TaskState.SHIPPED: "Checked and merged to the main branch.",
    TaskState.ABANDONED: "Dropped on purpose.",
    # FAILED, BLOCKED, NEEDS_HUMAN are built per-call below — they carry detail.
}


def plain_reason(
    state: TaskState,
    failure_class: FailureClass | None = None,
    offending_path: str | None = None,
    gate_names: Sequence[str] = (),
) -> str:
    """One plain-English sentence for a derived state — no jargon, for a
    non-engineer reading `/` or `/t/{id}`. `failure_class`/`offending_path`/
    `gate_names` add detail for FAILED, BLOCKED, NEEDS_HUMAN and STALE where
    the generic sentence alone would not say what happened or why.

    This mirrors `derive_task_state`'s conclusions in prose; it does not
    re-derive anything itself, so it must be called with the same task's own
    `failure`/`offending_path`/gate names, never guessed.
    """
    gates_text = ", ".join(gate_names) if gate_names else None

    if state is TaskState.STALE:
        base = _PLAIN_STATE_TEXT[TaskState.STALE]
        if offending_path:
            return base.replace("files changed afterwards", f"files changed afterwards (e.g. {offending_path})")
        return base

    if state is TaskState.FAILED:
        if gates_text:
            return f"A check failed: {gates_text}."
        return "A check failed."

    if state is TaskState.BLOCKED:
        if failure_class in (FailureClass.INFRASTRUCTURE, FailureClass.ENVIRONMENT):
            return "Stopped — something outside the code is missing (e.g. a service or a decision)."
        return "Stopped — something outside the code is missing (e.g. a service or a decision)."

    if state is TaskState.NEEDS_HUMAN:
        if gates_text:
            return f"Needs a decision from a person: unresolved on {gates_text}."
        return "Needs a decision from a person."

    return _PLAIN_STATE_TEXT.get(state, "Unrecognized state.")


def progress(states: Iterable[TaskState]) -> Progress:
    """design.md §3 — ledger-only, stated as a count, never a bare percentage."""
    seen = list(states)
    counted = [s for s in seen if s is not TaskState.ABANDONED]
    done = [s for s in counted if s in (TaskState.VERIFIED, TaskState.SHIPPED)]
    return Progress(
        completed=len(done),
        total=len(counted),
        text=(
            f"{len(done)} of {len(counted)} ledger tasks verified or shipped "
            "(ledger-only; scope beyond the ledger unknown)"
        ),
    )
