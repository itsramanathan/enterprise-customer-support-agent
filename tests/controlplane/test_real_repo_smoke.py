"""Smoke test over THIS repository — the fast path only (design.md §6).

The verification engine takes roughly 145 seconds, so it is deliberately not
run here; `test_verifier.py` covers the wrapper over a fixture repo instead.
Nothing in this file hardcodes a sha, a branch, or a checkout path: it asserts
the SHAPE of what the control plane reports, so it keeps meaning something as
the ledger moves on.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.controlplane import snapshot
from tools.controlplane.model import Provenance, TaskState, Unavailable

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def factory() -> object:
    return snapshot.build_snapshot(repo_root=REPO_ROOT)


def test_the_repository_appears_as_one_project(factory: object) -> None:
    assert len(factory.projects) >= 1  # type: ignore[attr-defined]
    project = factory.projects[0]  # type: ignore[attr-defined]
    assert isinstance(project.current_head, str) and len(project.current_head) == 40
    assert not isinstance(project.branch, Unavailable)


def test_every_ledger_task_is_present(factory: object) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    ids = {t.task_id for t in project.tasks}
    expected = {f"TASK-{n:04d}" for n in range(1, 13)}
    assert expected <= ids, f"missing: {sorted(expected - ids)}"


def test_no_task_record_failed_to_load(factory: object) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    assert project.load_errors == ()


def test_every_task_has_a_derived_state_and_a_reason(factory: object) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    for task in project.tasks:
        assert isinstance(task.status_derived, TaskState)
        assert task.derived_reason, f"{task.task_id} has no derivation reason"


def test_any_stale_task_names_the_offending_commit_and_path(factory: object) -> None:
    """No hardcoded sha: whatever staled the ledger, it must be NAMED."""
    project = factory.projects[0]  # type: ignore[attr-defined]
    stale = [t for t in project.tasks if t.status_derived is TaskState.STALE]
    if not stale:
        pytest.skip("no task in this ledger is currently STALE")
    for task in stale:
        assert task.offending_commit, f"{task.task_id} is STALE with no offending commit"
        assert task.offending_path, f"{task.task_id} is STALE with no offending path"
        assert task.offending_path in task.derived_reason
        assert task.affected_gates


def test_stale_tasks_are_classified_as_verification_not_as_test_failures(
    factory: object,
) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    for task in project.tasks:
        if task.status_derived is not TaskState.STALE:
            continue
        assert task.failure is not None
        assert task.failure.failure_class.value == "VERIFICATION"


def test_the_verification_panel_agrees_with_the_derived_state(factory: object) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    for task in project.tasks:
        panel = snapshot.verification_for(project, task.task_id)
        if task.status_derived is TaskState.STALE:
            assert panel.status == "STALE"
            assert task.offending_path in panel.reason


def test_agents_are_discovered_but_never_claim_activity(factory: object) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    assert project.agents, "the ledger names implementers and reviewers"
    for agent in project.agents:
        assert isinstance(agent.status, Unavailable)
        assert agent.roles


def test_events_are_derived_and_deterministically_ordered(factory: object) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    assert project.events
    stamps = [e.timestamp for e in project.events if isinstance(e.timestamp, str)]
    assert stamps == sorted(stamps)
    assert len({e.event_id for e in project.events}) == len(project.events)
    assert {e.provenance_kind for e in project.events} <= {
        Provenance.OBSERVED,
        Provenance.CLAIM,
    }


def test_progress_is_ledger_only(factory: object) -> None:
    project = factory.projects[0]  # type: ignore[attr-defined]
    assert "ledger task" in project.progress.text
    assert "%" not in project.progress.text
    assert project.progress.total >= 11  # TASK-0003 is abandoned and excluded


def test_the_verifier_result_is_absent_on_the_fast_path(factory: object) -> None:
    assert factory.verification.available is False  # type: ignore[attr-defined]
    assert "fast path" in factory.verification.reason  # type: ignore[attr-defined]


def test_the_snapshot_is_json_serializable(factory: object) -> None:
    from tools.controlplane.__main__ import snapshot_to_json

    text = snapshot_to_json(factory)  # type: ignore[arg-type]
    assert text.startswith("{")
    assert "TASK-0012" in text
    assert '"unavailable"' in text
