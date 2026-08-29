"""Agent identity (design.md §2, §14): agents are keyed (project, agent_id).

The ledger records an agent as a free-text string. Nothing makes the string
`reviewer-fable` in two different repositories the same process, so the control
plane must not merge them — and must never claim to know what either is doing.
"""

from __future__ import annotations

from typing import Callable

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane import snapshot
from tools.controlplane.model import Unavailable


def _shared_agent_repos(make_repo: Callable[..., FixtureRepo]) -> FixtureRepo:
    alpha = make_repo("alpha")
    beta = make_repo("beta")

    for repo, task_id in ((alpha, "TASK-0001"), (beta, "TASK-0007")):
        sha = repo.commit({"src/x.py": "x\n"}, message="feat")
        gates = repo.full_gates(head_sha=sha)
        gates["agentic_loop"]["reviewer"] = "reviewer-fable"
        gates["developer_loop"]["implementer"] = "shared-implementer"
        gates["agentic_loop"]["implementer"] = "shared-implementer"
        repo.write_task(
            task_id, status="verified", gates=gates, commits=[sha], agent="shared-implementer"
        )
        repo.commit(message=f"harness(gates): {task_id} gated")

    alpha.write_yaml(
        ".harness/factory.yaml",
        {
            "version": 1,
            "projects": [
                {"id": "alpha", "name": "Alpha", "root": ".", "default_branch": "main"},
                {"id": "beta", "name": "Beta", "root": "../beta", "default_branch": "main"},
            ],
        },
    )
    alpha.commit(message="harness: factory.yaml")
    return alpha


def test_the_same_agent_id_in_two_projects_is_two_agent_entries(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha = _shared_agent_repos(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)

    keys = {a.key for p in factory.projects for a in p.agents}
    assert ("alpha", "shared-implementer") in keys
    assert ("beta", "shared-implementer") in keys
    assert ("alpha", "reviewer-fable") in keys
    assert ("beta", "reviewer-fable") in keys


def test_an_agents_task_ids_never_leak_across_projects(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha = _shared_agent_repos(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)
    by_key = {a.key: a for p in factory.projects for a in p.agents}

    assert by_key[("alpha", "shared-implementer")].task_ids == ("TASK-0001",)
    assert by_key[("beta", "shared-implementer")].task_ids == ("TASK-0007",)


def test_roles_are_derived_from_where_the_id_appears(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha = _shared_agent_repos(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)
    by_key = {a.key: a for p in factory.projects for a in p.agents}

    assert "executor" in by_key[("alpha", "shared-implementer")].roles
    assert by_key[("alpha", "reviewer-fable")].roles == ("reviewer",)


def test_no_agent_ever_claims_live_activity(
    make_repo: Callable[..., FixtureRepo],
) -> None:
    alpha = _shared_agent_repos(make_repo)
    factory = snapshot.build_snapshot(repo_root=alpha.root)
    for project in factory.projects:
        for agent in project.agents:
            assert isinstance(agent.status, Unavailable)
            assert isinstance(agent.current_objective, Unavailable)
            assert isinstance(agent.worktree, Unavailable)


def test_an_agent_id_appearing_only_as_a_reviewer_is_not_an_executor(
    repo: FixtureRepo,
) -> None:
    sha = repo.commit({"src/x.py": "x\n"}, message="feat")
    gates = repo.full_gates(head_sha=sha)
    gates["agentic_loop"]["reviewer"] = "only-a-reviewer"
    repo.write_task("TASK-0001", status="verified", gates=gates, commits=[sha], agent="the-builder")
    repo.commit(message="harness(gates): gated")

    project = snapshot.build_snapshot(repo_root=repo.root).projects[0]
    by_id = {a.agent_id: a for a in project.agents}
    assert by_id["only-a-reviewer"].roles == ("reviewer",)
    assert "executor" in by_id["the-builder"].roles
    assert "executor" not in by_id["only-a-reviewer"].roles
