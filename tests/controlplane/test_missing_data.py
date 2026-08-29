"""Missing data (design.md §15, §25): unknown renders as unknown, with a reason.

Every assertion here is the same assertion in a different place — the control
plane must never substitute a plausible default (0 tests, "just now", the
current branch) for something it could not determine.
"""

from __future__ import annotations

from typing import Callable

from tests.controlplane.conftest import FixtureRepo, gate_block
from tools.controlplane import snapshot
from tools.controlplane.model import TaskState, Unavailable


def test_absent_factory_yaml_falls_back_to_single_project_mode_with_a_note(
    repo: FixtureRepo,
) -> None:
    repo.write_task("TASK-0001", status="proposed", gates={}, commits=[])
    repo.commit(message="harness: propose")
    factory = snapshot.build_snapshot(repo_root=repo.root)
    assert len(factory.projects) == 1
    assert factory.projects[0].project_id == repo.root.name
    assert any("factory.yaml absent" in note for note in factory.notes)
    assert factory.mode == "live"


def test_absent_kickoff_leaves_the_project_description_unavailable(repo: FixtureRepo) -> None:
    repo.write_task("TASK-0001", status="proposed", gates={}, commits=[])
    repo.commit(message="harness: propose")
    project = snapshot.build_snapshot(repo_root=repo.root).projects[0]
    assert isinstance(project.description, Unavailable)
    assert "kickoff" in project.description.reason.lower()


def test_a_task_with_no_commits_has_started_at_unavailable(repo: FixtureRepo) -> None:
    repo.write_task("TASK-0001", status="in-progress", gates={}, commits=[])
    repo.commit(message="harness: propose")
    task = snapshot.build_snapshot(repo_root=repo.root).projects[0].tasks[0]
    assert isinstance(task.started_at, Unavailable)
    assert isinstance(task.current_commit, Unavailable)
    assert task.status_derived is TaskState.RUNNING


def test_a_gate_with_no_ran_at_reports_unavailable_not_a_timestamp(repo: FixtureRepo) -> None:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat")
    gates = repo.full_gates(head_sha=sha)
    gates["developer_loop"] = gate_block(base_sha=sha, head_sha=sha, drop=("ran_at",))
    repo.write_task("TASK-0001", status="gated", gates=gates, commits=[sha])
    repo.commit(message="harness(gates): gated")

    task = snapshot.build_snapshot(repo_root=repo.root).projects[0].tasks[0]
    dev = [g for g in task.gates if g.name == "developer_loop"][0]
    assert isinstance(dev.ran_at, Unavailable)


def test_a_gate_with_unparseable_evidence_reports_counts_unavailable_not_zero(
    repo: FixtureRepo,
) -> None:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat")
    gates = repo.full_gates(head_sha=sha)
    gates["developer_loop"]["evidence"] = "the runner printed nothing useful"
    repo.write_task("TASK-0001", status="verified", gates=gates, commits=[sha])
    repo.commit(message="harness(gates): gated")

    task = snapshot.build_snapshot(repo_root=repo.root).projects[0].tasks[0]
    dev = [g for g in task.gates if g.name == "developer_loop"][0]
    assert dev.tests.available is False
    assert dev.tests.passed is None
    assert dev.tests.reason


def test_a_missing_gate_block_is_a_missing_gate_not_a_pass(repo: FixtureRepo) -> None:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat")
    gates = repo.full_gates(head_sha=sha)
    del gates["browser_qa"]
    repo.write_task("TASK-0001", status="verified", gates=gates, commits=[sha])
    repo.commit(message="harness(gates): gated")

    task = snapshot.build_snapshot(repo_root=repo.root).projects[0].tasks[0]
    browser = [g for g in task.gates if g.name == "browser_qa"][0]
    assert browser.status_claim is None
    assert browser.valid_pass is False
    assert task.status_derived is TaskState.NEEDS_HUMAN


def test_every_agent_reports_activity_as_unavailable(repo: FixtureRepo) -> None:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat")
    repo.write_task(
        "TASK-0001", status="verified", gates=repo.full_gates(head_sha=sha), commits=[sha]
    )
    repo.commit(message="harness(gates): gated")

    project = snapshot.build_snapshot(repo_root=repo.root).projects[0]
    assert project.agents
    for agent in project.agents:
        assert isinstance(agent.status, Unavailable)
        assert isinstance(agent.current_objective, Unavailable)
        assert isinstance(agent.current_tool, Unavailable)
        assert isinstance(agent.current_file, Unavailable)
        assert isinstance(agent.model, Unavailable)
        assert isinstance(agent.parent_agent, Unavailable)


def test_an_empty_ledger_reports_project_status_unavailable(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    empty = make_repo()
    project = snapshot.build_snapshot(repo_root=empty.root).projects[0]
    assert project.tasks == ()
    assert isinstance(project.status, Unavailable)


def test_an_unreadable_task_record_becomes_a_load_error_not_a_crash(repo: FixtureRepo) -> None:
    (repo.root / ".harness" / "tasks" / "TASK-0002.yaml").write_text(
        "id: TASK-0002\nid: TASK-0002\n", encoding="utf-8"
    )
    repo.write_task("TASK-0001", status="proposed", gates={}, commits=[])
    repo.commit(message="harness: two records, one broken")

    project = snapshot.build_snapshot(repo_root=repo.root).projects[0]
    assert [t.task_id for t in project.tasks] == ["TASK-0001"]
    assert any("TASK-0002" in err for err in project.load_errors)


def test_the_control_plane_always_publishes_its_own_limitations(repo: FixtureRepo) -> None:
    factory = snapshot.build_snapshot(repo_root=repo.root)
    ids = {lim.id for lim in factory.limitations}
    assert "CP-LIM-agent-telemetry" in ids
    assert "CP-LIM-no-cost" in ids


def test_the_verifier_is_unavailable_until_it_has_run(repo: FixtureRepo) -> None:
    factory = snapshot.build_snapshot(repo_root=repo.root)
    assert factory.verification.available is False
    assert factory.verification.reason
    assert isinstance(factory.verification.head_sha, Unavailable)
