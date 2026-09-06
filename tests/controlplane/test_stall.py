"""The stall detector (team-lead task A3): a `running` subtask, or a task
claimed `in-progress`/`gated`, with no observed activity in the last
`stall_minutes` gets flagged `stalled: True`. Also covers the sibling
"uncommitted gate write" signal — a worktree task record with unstaged
changes on disk.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane import snapshot

# The fixture writes every YAML file at real "now" (test run time), so a
# freshly-written sidecar always LOOKS like current filesystem activity —
# the mtime signal never falls out of the stall window on its own. To test
# the "genuinely old, nobody has touched this worktree" case honestly, we
# backdate every file under `.harness/` to match the fixture's own commit
# timestamps (conftest's `_BASE_EPOCH`), which is what a worktree nobody
# has touched in years actually looks like on disk.
_OLD_EPOCH = 1_700_000_000


def _backdate_harness(repo: FixtureRepo) -> None:
    harness_dir = repo.harness_dir
    for dirpath, _dirnames, filenames in os.walk(harness_dir):
        for name in filenames:
            path = os.path.join(dirpath, name)
            os.utime(path, (_OLD_EPOCH, _OLD_EPOCH))


def test_running_subtask_with_old_commit_is_flagged(repo: FixtureRepo) -> None:
    # conftest's fixture commits are stamped in 2023 (far in the past
    # relative to real now) — an old commit with no other activity signal
    # is exactly the "agent looks stopped" case the detector exists for.
    sha = repo.commit({"src/a.py": "a\n"}, message="feat: base")
    repo.write_task(
        "TASK-0030",
        status="in-progress",
        title="parent task",
        gates={},
        commits=[sha],
    )
    repo.write_yaml(
        ".harness/tasks/TASK-0030.subtasks.yaml",
        {
            "task": "TASK-0030",
            "subtasks": [
                {
                    "id": "0030.1",
                    "title": "running but silent",
                    "owned_paths": ["src/"],
                    "agent": "sub-agent",
                    "model": "sonnet",
                    "status": "running",
                    "commits": [sha],
                    "blocking_reason": None,
                }
            ],
        },
    )
    repo.commit(message="harness: subtasks sidecar")
    _backdate_harness(repo)

    factory = snapshot.build_snapshot(repo_root=repo.root, stall_minutes=45)
    task = next(t for t in factory.projects[0].tasks if t.task_id == "TASK-0030")
    sub = task.subtasks[0]
    assert sub.stalled is True
    assert isinstance(sub.stalled_for, str)


def test_fresh_running_subtask_is_not_flagged(repo: FixtureRepo) -> None:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat: base")
    repo.write_task(
        "TASK-0031",
        status="in-progress",
        title="parent task",
        gates={},
        commits=[sha],
    )
    now = datetime.now(timezone.utc).isoformat()
    repo.write_yaml(
        ".harness/tasks/TASK-0031.subtasks.yaml",
        {
            "task": "TASK-0031",
            "subtasks": [
                {
                    "id": "0031.1",
                    "title": "running and active",
                    "owned_paths": ["src/"],
                    "agent": "sub-agent",
                    "model": "sonnet",
                    "status": "running",
                    "commits": [],
                    "updated_at": now,
                    "blocking_reason": None,
                }
            ],
        },
    )
    repo.commit(message="harness: subtasks sidecar")

    factory = snapshot.build_snapshot(repo_root=repo.root, stall_minutes=45)
    task = next(t for t in factory.projects[0].tasks if t.task_id == "TASK-0031")
    sub = task.subtasks[0]
    assert sub.stalled is False


def _add_worktree(repo: FixtureRepo, dirname: str, branch: str) -> FixtureRepo:
    wt_path = repo.root.parent / dirname
    repo.git("worktree", "add", "-b", branch, str(wt_path), "HEAD")
    return FixtureRepo(root=wt_path)


def test_uncommitted_worktree_record_is_flagged(repo: FixtureRepo) -> None:
    base_sha = repo.commit({"src/a.py": "a\n"}, message="feat: base")
    wt = _add_worktree(repo, "wt-0032", "task/0032-uncommitted")

    # Written to disk but never `git add`/`git commit`-ed in the worktree —
    # the "gate write landed without a commit" case this signal exists for.
    wt.write_task(
        "TASK-0032",
        status="gated",
        title="worktree task, uncommitted record",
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
                    "worktrees": [{"path": "../wt-0032", "branch": "task/0032-uncommitted"}],
                }
            ],
        },
    )
    repo.commit(message="harness: factory.yaml with worktree")

    factory = snapshot.build_snapshot(repo_root=repo.root)
    task = next(t for t in factory.projects[0].tasks if t.task_id == "TASK-0032")
    assert task.record_uncommitted is True
    assert isinstance(task.record_uncommitted_note, str)
    assert "not committed" in task.record_uncommitted_note
