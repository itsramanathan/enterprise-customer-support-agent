"""Reviewer-authored adversarial cases (directive §33) — ordering of design.md §3 rules.

Not written by the builder. Targets the §3 "first match wins" derivation
ORDER, which is where a builder most plausibly deviates while still passing
its own tests, plus the §4 traps.
"""

from __future__ import annotations

from typing import Any

import pytest

from tools.controlplane import derive
from tools.controlplane.model import (
    Confidence,
    FailureClass,
    GateObservation,
    TaskState,
    Unavailable,
)


def gate(
    name: str,
    *,
    status: str | None = "pass",
    required: bool = True,
    provenance_complete: bool = True,
    fresh: bool | None = True,
    reason_code: str | None = None,
    diff_sha256_matches: bool | None = None,
    offending: tuple[str, str] | None = None,
) -> GateObservation:
    return GateObservation(
        name=name,
        required=required,
        status_claim=status,
        provenance_complete=provenance_complete,
        missing_fields=(),
        fresh=fresh,
        freshness_reason="adversarial",
        offending_commit=offending[0] if offending else None,
        offending_path=offending[1] if offending else None,
        diff_sha256_matches=diff_sha256_matches,
        diff_sha256_reason="",
        reason_code=reason_code,
        ran_at=Unavailable("adversarial"),
        reviewer=Unavailable("adversarial"),
        implementer=Unavailable("adversarial"),
        base_sha=Unavailable("adversarial"),
        head_sha=Unavailable("adversarial"),
        evidence_excerpt=Unavailable("adversarial"),
        evidence_artifacts=None,
        tests=derive.parse_test_counts(None, gate_name=name),
    )


def all_gates(**kw: Any) -> list[GateObservation]:
    return [gate(n, **kw) for n in derive.REQUIRED_GATE_NAMES]


def derived(claim, gates, *, on_default_branch=None, blocking_findings=()):
    return derive.derive_task_state(
        status_claim=claim,
        gates=gates,
        commits_reachable_from_default_branch=on_default_branch,
        blocking_findings=blocking_findings,
    )


AGENTIC = "agentic_loop"


# --- ORDER: rule 3 (infrastructure) must beat rule 8 (claim verified/complete) ---


@pytest.mark.parametrize("claim", ["complete", "verified", "gated"])
@pytest.mark.parametrize(
    "code",
    ["infrastructure_unavailable", "runner_unavailable", "unrelated_suite_import_failed"],
)
def test_infra_reason_beats_a_completion_claim(claim: str, code: str) -> None:
    """A task CLAIMING complete whose gate never ran on real infra is BLOCKED,
    not VERIFIED/SHIPPED. Rule 3 precedes rule 8."""
    gates = all_gates()
    gates[0] = gate(gates[0].name, status="fail", reason_code=code)
    d = derived(claim, gates, on_default_branch=True)
    assert d.state is TaskState.BLOCKED, f"{claim}+{code} -> {d.state}"
    assert d.failure is not None and d.failure.failure_class is FailureClass.INFRASTRUCTURE or code == (
        "unrelated_suite_import_failed"
    )


def test_infra_reason_beats_plain_fail_rule3_before_rule4() -> None:
    """A gate that is BOTH fail and infrastructure_unavailable is BLOCKED
    (rule 3), never FAILED (rule 4)."""
    gates = all_gates()
    gates[0] = gate(
        gates[0].name, status="fail", reason_code="infrastructure_unavailable"
    )
    d = derived("in-progress", gates)
    assert d.state is TaskState.BLOCKED
    assert d.failure is not None and d.failure.failure_class is FailureClass.INFRASTRUCTURE


def test_unrelated_suite_import_failed_is_environment_not_test() -> None:
    gates = all_gates()
    gates[0] = gate(
        gates[0].name, status="fail", reason_code="unrelated_suite_import_failed"
    )
    d = derived("in-progress", gates)
    assert d.state is TaskState.BLOCKED
    assert d.failure is not None and d.failure.failure_class is FailureClass.ENVIRONMENT


# --- ORDER: rule 4 (gate fail) must beat rule 8 ---


@pytest.mark.parametrize("claim", ["complete", "verified"])
def test_a_failing_gate_beats_a_completion_claim(claim: str) -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, status="fail", reason_code="proof_failed")
    d = derived(claim, gates, on_default_branch=True)
    assert d.state is TaskState.FAILED, f"{claim} with failing gate -> {d.state}"
    assert d.failure is not None and d.failure.failure_class is FailureClass.TEST


# --- ORDER: rule 5 (diff_sha256) must beat rule 8 ---


@pytest.mark.parametrize("claim", ["complete", "verified"])
def test_diff_sha_mismatch_beats_a_completion_claim(claim: str) -> None:
    """All gates pass and fresh, on default branch — but the agentic_loop diff
    does not recompute. That is PROVENANCE/FAILED, never SHIPPED."""
    gates = [
        gate(n, diff_sha256_matches=False if n == AGENTIC else None)
        for n in derive.REQUIRED_GATE_NAMES
    ]
    d = derived(claim, gates, on_default_branch=True)
    assert d.state is TaskState.FAILED, f"{claim} + diff mismatch -> {d.state}"
    assert d.failure is not None and d.failure.failure_class is FailureClass.PROVENANCE
    assert d.failure.confidence is Confidence.HIGH


# --- required vs non-required ---


def test_a_non_required_failing_gate_does_not_drive_state() -> None:
    """§3 speaks only of REQUIRED gates (G). An optional gate failing must not
    make a healthy task FAILED."""
    gates = all_gates()
    gates.append(gate("some_optional_gate", status="fail", required=False,
                      reason_code="proof_failed"))
    d = derived("verified", gates)
    assert d.state is not TaskState.FAILED
    assert d.state in (TaskState.VERIFIED, TaskState.SHIPPED)


# --- §4 trap: "did not run" must never render as a failed test ---


@pytest.mark.parametrize("code", ["proof_skipped", "proof_not_collected"])
def test_did_not_run_is_verification_never_test(code: str) -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, status="fail", reason_code=code)
    d = derived("in-progress", gates)
    assert d.failure is not None and d.failure.failure_class is FailureClass.VERIFICATION, (
        f"{code} classified {d.failure} — a test that DID NOT RUN must "
        "never be reported as a test failure"
    )
    assert d.failure.failure_class is not FailureClass.TEST


# --- rule 8 sub-ordering: STALE vs NEEDS_HUMAN ---


def test_stale_gate_reports_the_offending_commit_and_path() -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, fresh=False, offending=("deadbee", "docs/x.md"))
    d = derived("verified", gates)
    assert d.state is TaskState.STALE
    assert "deadbee" in (d.reason or "") or any(
        g.offending_commit == "deadbee" for g in d.affected_gates or ()
    )


def test_incomplete_provenance_on_a_complete_claim_is_needs_human() -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, provenance_complete=False)
    d = derived("complete", gates, on_default_branch=True)
    assert d.state is TaskState.NEEDS_HUMAN


def test_pending_gate_on_a_complete_claim_is_needs_human_not_shipped() -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, status="pending")
    d = derived("complete", gates, on_default_branch=True)
    assert d.state is TaskState.NEEDS_HUMAN


# --- §3.9 overlay: exempt codes must NOT promote; others must ---


@pytest.mark.parametrize(
    "code",
    ["gate.unprovenanced_pass", "entailment.verified", "entailment.complete"],
)
def test_staleness_explaining_findings_do_not_overlay(code: str) -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, fresh=False, offending=("deadbee", "docs/x.md"))
    d = derived("verified", gates, blocking_findings=(code,))
    assert d.state is TaskState.STALE, f"{code} wrongly promoted to {d.state}"


@pytest.mark.parametrize(
    "code",
    [
        "commits.missing",
        "record.malformed",
        "schema.violation",
        "entailment.complete_reconciliation",
        "proof.dead_path",
        "limitation.overdue",
    ],
)
def test_unrelated_blocking_findings_overlay_needs_human(code: str) -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, fresh=False, offending=("deadbee", "docs/x.md"))
    d = derived("verified", gates, blocking_findings=(code,))
    assert d.state is TaskState.NEEDS_HUMAN, f"{code} failed to overlay ({d.state})"
    assert code in (d.reason or "") or code in str(getattr(d, "overlay_reason", ""))


# --- SHIPPED requires reachability; unknown reachability must not fabricate ---


def test_complete_with_unknown_reachability_is_not_shipped() -> None:
    """commits_reachable_from_default_branch=None means we could not observe it.
    §0: never invent. Must not claim SHIPPED."""
    d = derived("complete", all_gates(), on_default_branch=None)
    assert d.state is not TaskState.SHIPPED


# --- abandoned is terminal and beats everything, including a failing gate ---


def test_abandoned_beats_a_failing_gate() -> None:
    gates = all_gates()
    gates[0] = gate(gates[0].name, status="fail", reason_code="proof_failed")
    d = derived("abandoned", gates)
    assert d.state is TaskState.ABANDONED


# --- no gates at all ---


def test_verified_claim_with_zero_gates_is_not_silently_verified() -> None:
    """A task with commits but NO gate records must not be reported VERIFIED on
    the strength of its own claim alone."""
    d = derived("verified", [])
    assert d.state in (TaskState.NEEDS_HUMAN, TaskState.VERIFYING), d.state


def test_unknown_claim_string_does_not_crash() -> None:
    d = derived("some-status-nobody-defined", all_gates())
    assert isinstance(d.state, TaskState)
