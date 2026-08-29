"""Multi-project isolation (design.md §2, §24) — from day one, not retrofitted.

Two projects sharing a task id is the case that breaks a control plane whose
keys are task ids rather than (project, task). It is exercised here explicitly.
"""

from __future__ import annotations

from typing import Callable

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane import ledger, snapshot
from tools.controlplane.model import TaskState


def _two_projects(make_repo: Callable[..., FixtureRepo]) -> tuple[FixtureRepo, FixtureRepo]:
    alpha = make_repo("alpha")
    beta = make_repo("beta")

    # factory.yaml is committed FIRST, deliberately: `.harness/factory.yaml`
    # matches neither the task-ledger floor nor the attestation allowlist, so
    # committing it AFTER a task was gated would stale that task's gates — the
    # correct behaviour, and a real consequence of adding the file to a live
    # repo, but not what these tests are about.
    alpha.write_yaml(
        ".harness/factory.yaml",
        {
            "version": 1,
            "projects": [
                {
                    "id": "alpha",
                    "name": "Alpha",
                    "root": ".",
                    "default_branch": "main",
                    "ledger": ".harness",
                },
                {
                    "id": "beta",
                    "name": "Beta",
                    "root": "../beta",
                    "default_branch": "main",
                    "ledger": ".harness",
                },
            ],
        },
    )
    alpha.commit(message="harness: factory.yaml")

    a_sha = alpha.commit({"src/a.py": "a\n"}, message="feat: a")
    alpha.write_task(
        "TASK-0001",
        status="verified",
        title="alpha task",
        gates=alpha.full_gates(head_sha=a_sha),
        commits=[a_sha],
        agent="alpha-implementer",
    )
    alpha.commit(message="harness(gates): TASK-0001 gated")

    b_sha = beta.commit({"src/b.py": "b\n"}, message="feat: b")
    beta.write_task(
        "TASK-0001",
        status="in-progress",
        title="beta task",
        gates={},
        commits=[b_sha],
        agent="beta-implementer",
    )
    beta.commit(message="harness: TASK-0001 in progress")
    return alpha, beta


def test_factory_yaml_root_is_resolved_against_the_repo_that_owns_the_harness_dir(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha, beta = _two_projects(make_repo)
    config = ledger.load_factory_config(alpha.root)
    by_id = {p.project_id: p for p in config.projects}
    assert by_id["alpha"].root == alpha.root.resolve()
    assert by_id["beta"].root == beta.root.resolve()
    assert by_id["alpha"].harness_dir == alpha.root.resolve() / ".harness"


def test_both_projects_appear_with_isolated_ids(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha, _beta = _two_projects(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)
    assert [p.project_id for p in factory.projects] == ["alpha", "beta"]


def test_the_same_task_id_in_both_projects_does_not_collide(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha, _beta = _two_projects(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)
    by_project = {p.project_id: p for p in factory.projects}

    a_task = by_project["alpha"].tasks[0]
    b_task = by_project["beta"].tasks[0]
    assert a_task.task_id == b_task.task_id == "TASK-0001"
    assert a_task.project_id == "alpha"
    assert b_task.project_id == "beta"
    assert a_task.title == "alpha task"
    assert b_task.title == "beta task"
    assert a_task.status_derived is TaskState.VERIFIED
    assert b_task.status_derived is TaskState.RUNNING


def test_each_project_reports_its_own_head_and_progress(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha, beta = _two_projects(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)
    by_project = {p.project_id: p for p in factory.projects}

    assert by_project["alpha"].current_head == alpha.head()
    assert by_project["beta"].current_head == beta.head()
    assert by_project["alpha"].current_head != by_project["beta"].current_head
    assert by_project["alpha"].progress.completed == 1
    assert by_project["beta"].progress.completed == 0


def test_events_are_never_attributed_across_projects(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha, _beta = _two_projects(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)
    for project in factory.projects:
        for event in project.events:
            assert event.project_id == project.project_id


def test_a_project_whose_root_is_missing_is_reported_not_fatal(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha = make_repo("alpha")
    alpha.write_yaml(
        ".harness/factory.yaml",
        {
            "version": 1,
            "projects": [
                {"id": "alpha", "name": "Alpha", "root": ".", "default_branch": "main"},
                {"id": "ghost", "name": "Ghost", "root": "../nowhere", "default_branch": "main"},
            ],
        },
    )
    alpha.commit(message="harness: factory.yaml with a missing project")

    factory = snapshot.build_snapshot(repo_root=alpha.root)
    by_id = {p.project_id: p for p in factory.projects}
    assert "ghost" in by_id
    assert by_id["ghost"].load_errors
    assert by_id["ghost"].tasks == ()
