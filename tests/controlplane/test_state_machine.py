"""State-machine derivation (design.md §3) — one case per derived state.

These tests are deliberately pure: they exercise `derive.derive_task_state`
over constructed `GateObservation`s, with no git repo and no filesystem, so a
regression in the derivation rules cannot hide behind a fixture problem.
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
    provenance_complete: bool = True,
    fresh: bool | None = True,
    reason_code: str | None = None,
    diff_sha256_matches: bool | None = None,
    offending: tuple[str, str] | None = None,
) -> GateObservation:
    """A GateObservation with only the fields the state machine reads."""
    return GateObservation(
        name=name,
        required=True,
        status_claim=status,
        provenance_complete=provenance_complete,
        missing_fields=(),
        fresh=fresh,
        freshness_reason="constructed",
        offending_commit=offending[0] if offending else None,
        offending_path=offending[1] if offending else None,
        diff_sha256_matches=diff_sha256_matches,
        diff_sha256_reason="",
        reason_code=reason_code,
        ran_at=Unavailable("constructed fixture"),
        reviewer=Unavailable("constructed fixture"),
        implementer=Unavailable("constructed fixture"),
        base_sha=Unavailable("constructed fixture"),
        head_sha=Unavailable("constructed fixture"),
        evidence_excerpt=Unavailable("constructed fixture"),
        evidence_artifacts=None,
        tests=derive.parse_test_counts(None, gate_name=name),
    )


def all_gates(**kwargs: Any) -> list[GateObservation]:
    return [gate(n, **kwargs) for n in derive.REQUIRED_GATE_NAMES]


def derived(
    claim: str | None,
    gates: list[GateObservation],
    *,
    on_default_branch: bool | None = None,
    blocking_findings: tuple[str, ...] = (),
) -> derive.DerivedState:
    return derive.derive_task_state(
        status_claim=claim,
        gates=gates,
        commits_reachable_from_default_branch=on_default_branch,
        blocking_findings=blocking_findings,
    )


# --- one case per state -------------------------------------------------


def test_abandoned_claim_is_terminal() -> None:
    assert derived("abandoned", all_gates(status="pending")).state is TaskState.ABANDONED


def test_proposed_is_planned_and_retrieved_is_ready() -> None:
    assert derived("proposed", all_gates(status="pending")).state is TaskState.PLANNED
    assert derived("retrieved", all_gates(status="pending")).state is TaskState.READY


def test_in_progress_is_running() -> None:
    d = derived("in-progress", all_gates(status="pending"))
    assert d.state is TaskState.RUNNING


def test_in_progress_with_no_gates_stays_running_never_waiting() -> None:
    # design §3.6: WAITING is not inferrable — we cannot observe waiting.
    d = derived("in-progress", [])
    assert d.state is TaskState.RUNNING
    assert d.state is not TaskState.WAITING


def test_infrastructure_reason_code_is_blocked_not_failed() -> None:
    gates = [
        gate("developer_loop", status="fail", reason_code="infrastructure_unavailable"),
        gate("agentic_loop"),
        gate("browser_qa"),
    ]
    d = derived("gated", gates)
    assert d.state is TaskState.BLOCKED
    assert d.failure is not None
    assert d.failure.failure_class is FailureClass.INFRASTRUCTURE


def test_plain_gate_fail_is_failed() -> None:
    gates = [
        gate("developer_loop", status="fail", reason_code="proof_failed"),
        gate("agentic_loop"),
        gate("browser_qa"),
    ]
    d = derived("gated", gates)
    assert d.state is TaskState.FAILED
    assert d.failure is not None
    assert d.failure.failure_class is FailureClass.TEST


def test_agentic_diff_sha256_mismatch_is_failed_provenance() -> None:
    gates = [
        gate("developer_loop"),
        gate("agentic_loop", diff_sha256_matches=False),
        gate("browser_qa"),
    ]
    d = derived("gated", gates)
    assert d.state is TaskState.FAILED
    assert d.failure is not None
    assert d.failure.failure_class is FailureClass.PROVENANCE
    assert d.failure.confidence is Confidence.HIGH


def test_gated_with_agentic_pending_is_auditing() -> None:
    gates = [
        gate("developer_loop"),
        gate("agentic_loop", status="pending", provenance_complete=False),
        gate("browser_qa"),
    ]
    assert derived("gated", gates).state is TaskState.AUDITING


def test_gated_with_a_non_passing_non_agentic_gate_is_verifying() -> None:
    gates = [
        gate("developer_loop", status="pending", provenance_complete=False),
        gate("agentic_loop"),
        gate("browser_qa"),
    ]
    assert derived("gated", gates).state is TaskState.VERIFYING


def test_verified_claim_with_fresh_passing_gates_is_verified() -> None:
    assert derived("verified", all_gates()).state is TaskState.VERIFIED


def test_complete_claim_not_on_default_branch_is_verified_not_shipped() -> None:
    assert derived("complete", all_gates(), on_default_branch=False).state is TaskState.VERIFIED


def test_complete_claim_reachable_from_default_branch_is_shipped() -> None:
    assert derived("complete", all_gates(), on_default_branch=True).state is TaskState.SHIPPED


def test_verified_claim_with_stale_gate_is_stale_with_offending_commit() -> None:
    stale = gate("developer_loop", fresh=False, offending=("deadbee", "src/x.py"))
    gates = [stale, gate("agentic_loop"), gate("browser_qa")]
    d = derived("complete", gates)
    assert d.state is TaskState.STALE
    assert d.offending_commit == "deadbee"
    assert d.offending_path == "src/x.py"
    assert "src/x.py" in d.reason
    assert [g.name for g in d.affected_gates] == ["developer_loop"]
    assert d.failure is not None
    assert d.failure.failure_class is FailureClass.VERIFICATION


def test_complete_claim_with_incomplete_provenance_is_needs_human() -> None:
    gates = [
        gate("developer_loop", provenance_complete=False),
        gate("agentic_loop"),
        gate("browser_qa"),
    ]
    d = derived("complete", gates)
    assert d.state is TaskState.NEEDS_HUMAN
    assert "provenance" in d.reason.lower() or "contradict" in d.reason.lower()


def test_unrelated_blocking_finding_overlays_needs_human() -> None:
    d = derived("complete", all_gates(), blocking_findings=("commits.unreachable",))
    assert d.state is TaskState.NEEDS_HUMAN
    assert "commits.unreachable" in d.reason


def test_staleness_explaining_findings_do_not_overlay_needs_human() -> None:
    # design §3.9: these three codes are already explained by STALE.
    stale = gate("developer_loop", fresh=False, offending=("deadbee", "src/x.py"))
    gates = [stale, gate("agentic_loop"), gate("browser_qa")]
    d = derived(
        "complete",
        gates,
        blocking_findings=("gate.unprovenanced_pass", "entailment.complete", "entailment.verified"),
    )
    assert d.state is TaskState.STALE


# --- transition table ---------------------------------------------------


def test_transition_table_covers_every_state() -> None:
    assert set(derive.TRANSITIONS) == set(TaskState)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (TaskState.PLANNED, TaskState.READY),
        (TaskState.READY, TaskState.RUNNING),
        (TaskState.RUNNING, TaskState.VERIFYING),
        (TaskState.RUNNING, TaskState.BLOCKED),
        (TaskState.VERIFYING, TaskState.AUDITING),
        (TaskState.AUDITING, TaskState.VERIFIED),
        (TaskState.VERIFIED, TaskState.STALE),
        (TaskState.VERIFIED, TaskState.SHIPPED),
        (TaskState.STALE, TaskState.VERIFYING),
        (TaskState.BLOCKED, TaskState.RUNNING),
        (TaskState.FAILED, TaskState.RUNNING),
        (TaskState.NEEDS_HUMAN, TaskState.RUNNING),
    ],
)
def test_legal_transitions(src: TaskState, dst: TaskState) -> None:
    assert derive.transition_is_legal(src, dst)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (TaskState.PLANNED, TaskState.VERIFIED),
        (TaskState.READY, TaskState.SHIPPED),
        (TaskState.ABANDONED, TaskState.RUNNING),
        (TaskState.SHIPPED, TaskState.RUNNING),
    ],
)
def test_illegal_transitions(src: TaskState, dst: TaskState) -> None:
    assert not derive.transition_is_legal(src, dst)


def test_any_state_may_reach_needs_human_and_abandoned() -> None:
    for state in TaskState:
        if state in (TaskState.ABANDONED,):
            continue
        assert derive.transition_is_legal(state, TaskState.NEEDS_HUMAN)
        assert derive.transition_is_legal(state, TaskState.ABANDONED)


# --- project aggregate + progress ---------------------------------------


def test_project_status_is_the_worst_non_terminal_state() -> None:
    assert derive.project_status([TaskState.VERIFIED, TaskState.RUNNING]) is TaskState.RUNNING
    assert derive.project_status([TaskState.RUNNING, TaskState.NEEDS_HUMAN]) is TaskState.NEEDS_HUMAN
    assert derive.project_status([TaskState.STALE, TaskState.BLOCKED]) is TaskState.BLOCKED


def test_project_status_all_terminal_reports_the_best_terminal() -> None:
    assert derive.project_status([TaskState.SHIPPED, TaskState.VERIFIED]) is TaskState.VERIFIED
    assert derive.project_status([TaskState.SHIPPED]) is TaskState.SHIPPED


def test_project_status_of_an_empty_ledger_is_unavailable() -> None:
    assert isinstance(derive.project_status([]), Unavailable)


def test_progress_is_ledger_only_and_never_a_bare_percentage() -> None:
    p = derive.progress(
        [TaskState.VERIFIED, TaskState.SHIPPED, TaskState.RUNNING, TaskState.ABANDONED]
    )
    assert p.completed == 2
    assert p.total == 3  # abandoned excluded
    assert "ledger task" in p.text
    assert "%" not in p.text
