"""Freshness (design.md §8) — the adversarial cases from §33.

The rule under test is not "did something change" but "did something change
that is not ATTESTATION". A commit that only records evidence must leave a
verified task verified; the first commit that touches anything else must stale
it, and must name the commit and the path.
"""

from __future__ import annotations

from typing import Callable

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane import snapshot
from tools.controlplane.model import TaskState, Unavailable


def _task(repo: FixtureRepo, task_id: str) -> object:
    factory = snapshot.build_snapshot(repo_root=repo.root)
    project = factory.projects[0]
    found = [t for t in project.tasks if t.task_id == task_id]
    assert found, f"{task_id} missing from snapshot"
    return found[0]


def _verified_fixture(repo: FixtureRepo, task_id: str = "TASK-0001") -> str:
    """A task whose gates are a fresh provenance-complete pass at HEAD."""
    code_sha = repo.commit({"src/app.py": "print('one')\n"}, message="feat: app")
    repo.write_task(
        task_id,
        status="verified",
        gates=repo.full_gates(head_sha=code_sha),
        commits=[code_sha],
    )
    repo.commit(message=f"harness(gates): {task_id} gated")
    return code_sha


def test_a_task_gated_at_head_is_verified(repo: FixtureRepo) -> None:
    _verified_fixture(repo)
    task = _task(repo, "TASK-0001")
    assert task.status_derived is TaskState.VERIFIED  # type: ignore[attr-defined]


def test_the_ledger_record_commit_itself_does_not_stale_the_gate(repo: FixtureRepo) -> None:
    # The commit that WRITES the gate result is the floor case: if it staled
    # its own evidence, no task could ever durably reach verified.
    _verified_fixture(repo)
    repo.write_task(
        "TASK-0001",
        status="verified",
        gates=repo.full_gates(head_sha=repo.git("rev-parse", "HEAD~1")),
        commits=[repo.git("rev-parse", "HEAD~1")],
    )
    repo.commit(message="harness(gates): TASK-0001 re-gated")
    task = _task(repo, "TASK-0001")
    assert task.status_derived is TaskState.VERIFIED  # type: ignore[attr-defined]


def test_an_attestation_only_commit_leaves_the_task_verified(repo: FixtureRepo) -> None:
    _verified_fixture(repo)
    repo.commit({"docs/dreams/night.md": "a dream\n"}, message="docs: dream")
    task = _task(repo, "TASK-0001")
    assert task.status_derived is TaskState.VERIFIED  # type: ignore[attr-defined]


def test_a_non_attestation_commit_stales_the_task_and_names_commit_and_path(
    repo: FixtureRepo,
) -> None:
    _verified_fixture(repo)
    offending = repo.commit({"src/other.py": "print('two')\n"}, message="feat: other")
    task = _task(repo, "TASK-0001")
    assert task.status_derived is TaskState.STALE  # type: ignore[attr-defined]
    assert task.offending_commit == offending  # type: ignore[attr-defined]
    assert task.offending_path == "src/other.py"  # type: ignore[attr-defined]
    assert "src/other.py" in task.derived_reason  # type: ignore[attr-defined]
    assert set(task.affected_gates) == {  # type: ignore[attr-defined]
        "developer_loop",
        "agentic_loop",
        "browser_qa",
    }


def test_the_offending_commit_is_the_chronologically_first_one(repo: FixtureRepo) -> None:
    _verified_fixture(repo)
    first_bad = repo.commit({"src/a.py": "a\n"}, message="feat: a")
    repo.commit({"src/b.py": "b\n"}, message="feat: b")
    task = _task(repo, "TASK-0001")
    assert task.offending_commit == first_bad  # type: ignore[attr-defined]
    assert task.offending_path == "src/a.py"  # type: ignore[attr-defined]


def test_a_second_task_on_a_second_path_pattern_behaves_identically(
    repo: FixtureRepo,
) -> None:
    # §33 adversarial: not one task, one gate, one path pattern.
    _verified_fixture(repo, "TASK-0001")
    second_sha = repo.commit({"frontend/src/page.ts": "export {}\n"}, message="feat: page")
    repo.write_task(
        "TASK-0002",
        status="verified",
        gates=repo.full_gates(head_sha=second_sha),
        commits=[second_sha],
    )
    repo.commit(message="harness(gates): TASK-0002 gated")

    # TASK-0001 was staled by the frontend commit; TASK-0002 is fresh at it.
    one = _task(repo, "TASK-0001")
    two = _task(repo, "TASK-0002")
    assert one.status_derived is TaskState.STALE  # type: ignore[attr-defined]
    assert one.offending_path == "frontend/src/page.ts"  # type: ignore[attr-defined]
    assert two.status_derived is TaskState.VERIFIED  # type: ignore[attr-defined]

    # Now stale TASK-0002 too, on a different path than the one that staled 0001.
    bad = repo.commit({"tools/thing.py": "x = 1\n"}, message="chore: tool")
    two_again = _task(repo, "TASK-0002")
    assert two_again.status_derived is TaskState.STALE  # type: ignore[attr-defined]
    assert two_again.offending_commit == bad  # type: ignore[attr-defined]
    assert two_again.offending_path == "tools/thing.py"  # type: ignore[attr-defined]


def test_only_the_stale_gate_is_reported_as_affected(repo: FixtureRepo) -> None:
    fresh_sha = repo.commit({"src/app.py": "print('one')\n"}, message="feat: app")
    stale_sha = repo.git("rev-parse", "HEAD~1")
    gates = repo.full_gates(head_sha=fresh_sha)
    gates["browser_qa"]["head_sha"] = stale_sha
    gates["browser_qa"]["base_sha"] = stale_sha
    repo.write_task("TASK-0001", status="verified", gates=gates, commits=[fresh_sha])
    repo.commit(message="harness(gates): TASK-0001 gated")

    task = _task(repo, "TASK-0001")
    assert task.status_derived is TaskState.STALE  # type: ignore[attr-defined]
    assert task.affected_gates == ("browser_qa",)  # type: ignore[attr-defined]


def test_verification_panel_reports_status_and_reason(repo: FixtureRepo) -> None:
    _verified_fixture(repo)
    repo.commit({"src/other.py": "print('two')\n"}, message="feat: other")
    factory = snapshot.build_snapshot(repo_root=repo.root)
    project = factory.projects[0]
    verification = snapshot.verification_for(project, "TASK-0001")
    assert verification.status == "STALE"
    assert "src/other.py" in verification.reason
    assert verification.affected_evidence


def test_a_task_with_no_gates_at_all_reports_verification_none(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    repo = make_repo()
    repo.write_task("TASK-0009", status="proposed", gates={}, commits=[])
    repo.commit(message="harness: propose TASK-0009")
    factory = snapshot.build_snapshot(repo_root=repo.root)
    verification = snapshot.verification_for(factory.projects[0], "TASK-0009")
    assert verification.status == "NONE"
    assert isinstance(verification.verified_sha, Unavailable)
