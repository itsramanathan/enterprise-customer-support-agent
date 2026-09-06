"""Worktree awareness, the subtasks sidecar, and the `/` attention strip.

Nothing here fakes git: a real `git worktree add` on a real branch is the
only way to exercise "all git queries for this task run against its
worktree" honestly.
"""

from __future__ import annotations

from typing import Callable

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane import ledger, snapshot
from tools.controlplane.server import render_index


def _add_worktree(repo: FixtureRepo, dirname: str, branch: str) -> FixtureRepo:
    """Create a real `git worktree add` sibling of `repo.root`, at
    `repo.root.parent / dirname` — i.e. what `worktrees: [{path: ../dirname}]`
    in factory.yaml (resolved against `root: .`) will also point at."""
    wt_path = repo.root.parent / dirname
    repo.git("worktree", "add", "-b", branch, str(wt_path), "HEAD")
    return FixtureRepo(root=wt_path)


def test_task_only_in_worktree_appears_with_branch_and_source(
    repo: FixtureRepo,
) -> None:
    base_sha = repo.commit({"src/a.py": "a\n"}, message="feat: base")
    wt = _add_worktree(repo, "wt-0013", "task/0013-file-journey")

    wt.write_task(
        "TASK-0013",
        status="in-progress",
        title="worktree-only task",
        gates={},
        commits=[base_sha],
        agent="wt-implementer",
    )

    repo.write_yaml(
        ".harness/factory.yaml",
        {
            "version": 1,
            "projects": [
                {
                    "id": "main",
                    "name": "Main",
                    "root": ".",
                    "default_branch": "main",
                    "ledger": ".harness",
                    "worktrees": [{"path": "../wt-0013", "branch": "task/0013-file-journey"}],
                }
            ],
        },
    )
    repo.commit(message="harness: factory.yaml with worktree")

    factory = snapshot.build_snapshot(repo_root=repo.root)
    project = factory.projects[0]
    task = next(t for t in project.tasks if t.task_id == "TASK-0013")
    assert task.source_worktree == str(wt.root.resolve())
    assert task.branch == "task/0013-file-journey"

    status = next(w for w in project.worktrees_configured if w.branch == "task/0013-file-journey")
    assert status.available is True


def test_a_missing_worktree_path_is_unavailable_not_fatal(repo: FixtureRepo) -> None:
    repo.commit({"src/a.py": "a\n"}, message="feat: base")
    repo.write_yaml(
        ".harness/factory.yaml",
        {
            "version": 1,
            "projects": [
                {
                    "id": "main",
                    "name": "Main",
                    "root": ".",
                    "default_branch": "main",
                    "ledger": ".harness",
                    "worktrees": [{"path": "../nowhere", "branch": "gone"}],
                }
            ],
        },
    )
    repo.commit(message="harness: factory.yaml with missing worktree")

    factory = snapshot.build_snapshot(repo_root=repo.root)
    project = factory.projects[0]
    status = project.worktrees_configured[0]
    assert status.available is False
    assert "worktree missing" in str(status.reason)


def test_subtask_commit_outside_owned_paths_is_flagged(repo: FixtureRepo) -> None:
    sha = repo.commit({"src/a.py": "a\n", "docs/x.md": "x\n"}, message="feat: two files")
    repo.write_task(
        "TASK-0020",
        status="in-progress",
        title="parent task",
        gates={},
        commits=[sha],
    )
    repo.write_yaml(
        ".harness/tasks/TASK-0020.subtasks.yaml",
        {
            "task": "TASK-0020",
            "subtasks": [
                {
                    "id": "0020.1",
                    "title": "touches only src",
                    "owned_paths": ["src/"],
                    "agent": "sub-agent",
                    "model": "sonnet",
                    "status": "done",
                    "commits": [sha],
                    "blocking_reason": None,
                }
            ],
        },
    )
    repo.commit(message="harness: subtasks sidecar")

    factory = snapshot.build_snapshot(repo_root=repo.root)
    task = next(t for t in factory.projects[0].tasks if t.task_id == "TASK-0020")
    assert len(task.subtasks) == 1
    sub = task.subtasks[0]
    assert sub.commits_resolve is True
    assert sub.within_owned_paths is False
    assert "docs/x.md" in sub.offending_paths


def test_blocked_subtask_appears_in_attention_strip(repo: FixtureRepo) -> None:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat: base")
    repo.write_task(
        "TASK-0021",
        status="in-progress",
        title="parent task",
        gates={},
        commits=[sha],
    )
    repo.write_yaml(
        ".harness/tasks/TASK-0021.subtasks.yaml",
        {
            "task": "TASK-0021",
            "subtasks": [
                {
                    "id": "0021.1",
                    "title": "stuck",
                    "owned_paths": ["src/"],
                    "agent": "sub-agent",
                    "model": "sonnet",
                    "status": "blocked",
                    "commits": [],
                    "blocking_reason": "waiting on infra",
                }
            ],
        },
    )
    repo.commit(message="harness: blocked subtask")

    factory = snapshot.build_snapshot(repo_root=repo.root)
    project = factory.projects[0]
    attn = [a for a in project.attention if "0021.1" in str(a.task_id)]
    assert len(attn) == 1
    assert attn[0].decision_required == "waiting on infra"

    html = render_index(factory, cache=_fake_cache(repo.root))
    assert "0021.1" in html
    assert "waiting on infra" in html


def _fake_cache(root):  # type: ignore[no-untyped-def]
    from tools.controlplane.server import _SnapshotCache

    return _SnapshotCache(factory_root=root, watch_interval=0)
