"""Subtasks sidecar reader (docs/controlplane/subtasks.md).

`.harness/tasks/TASK-DDDD.subtasks.yaml` is a control-plane-only convention.
The harness never reads it — its task loader glob is anchored to
`TASK-DDDD.yaml` and nothing under `tools/harness/` globs `*.subtasks.yaml`.

This module reads the sidecar (read-only, same rule as everything else under
`tools/controlplane/`) and computes OBSERVED facts — commit resolution, last
commit timestamp, and owned-path containment — against whichever repository
the owning task's record actually lives in (the main checkout, or a
worktree), so a subtask's git facts are never checked against the wrong repo.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.controlplane import fsview, gitview, stall
from tools.controlplane.model import SubtaskView, Unavailable
from tools.harness._store import load_yaml


def sidecar_path(harness_dir: Path, task_id: str) -> Path:
    return harness_dir / "tasks" / f"{task_id}.subtasks.yaml"


def load_subtask_views(
    *,
    harness_dir: Path,
    task_id: str,
    repo_root: Path,
    stall_minutes: float = stall.DEFAULT_STALL_MINUTES,
    now: datetime | None = None,
) -> tuple[SubtaskView, ...]:
    """Every subtask row for `task_id`, or `()` if there is no sidecar, it is
    unreadable, or it does not parse into the expected shape. A malformed
    sidecar must not blank the rest of the dashboard."""
    path = sidecar_path(harness_dir, task_id)
    if not path.exists():
        return ()
    try:
        raw = load_yaml(path)
    except Exception:  # noqa: BLE001 — a bad sidecar is absent, not a crash
        return ()
    if not isinstance(raw, dict):
        return ()
    entries = raw.get("subtasks")
    if not isinstance(entries, list):
        return ()

    now = now or datetime.now(timezone.utc)
    # `harness_dir` here is already whichever checkout the owning task's
    # record actually lives in (main, or a worktree) — see the module
    # docstring — so its mtime IS the "task's worktree .harness/ dir" signal
    # the stall detector wants, for every subtask on this task alike.
    harness_mtime = fsview.max_mtime(harness_dir)

    return tuple(
        _build_view(entry, repo_root=repo_root, stall_minutes=stall_minutes, now=now, harness_mtime=harness_mtime)
        for entry in entries
        if isinstance(entry, dict)
    )


def _build_view(
    entry: dict[str, Any],
    *,
    repo_root: Path,
    stall_minutes: float = stall.DEFAULT_STALL_MINUTES,
    now: datetime | None = None,
    harness_mtime: float | None = None,
) -> SubtaskView:
    subtask_id = str(entry.get("id") or "(no id)")
    raw_commits = entry.get("commits")
    commits = tuple(str(c) for c in raw_commits if c) if isinstance(raw_commits, list) else ()
    raw_owned = entry.get("owned_paths")
    owned_paths = tuple(str(p) for p in raw_owned if p) if isinstance(raw_owned, list) else ()

    commits_resolve: bool | Unavailable
    last_commit_at: str | Unavailable
    resolved_shas = [sha for sha in commits if gitview.resolve(repo_root, sha) is not None]

    if not commits:
        commits_resolve = Unavailable("no commits recorded on this subtask")
        last_commit_at = Unavailable("no commits recorded on this subtask")
    else:
        commits_resolve = len(resolved_shas) == len(commits)
        dates = [
            meta.commit_date
            for sha in resolved_shas
            if (meta := gitview.commit_meta(repo_root, sha)) is not None
        ]
        last_commit_at = (
            max(dates) if dates else Unavailable("no recorded commit resolves in this repository")
        )

    within_owned: bool | Unavailable
    offenders: tuple[str, ...] = ()
    if not commits:
        within_owned = Unavailable("no commits recorded on this subtask")
    elif not owned_paths:
        within_owned = Unavailable("subtask declares no owned_paths")
    elif not resolved_shas:
        within_owned = Unavailable("no recorded commit resolves in this repository")
    else:
        offending: set[str] = set()
        for sha in resolved_shas:
            for changed in gitview.files_changed(repo_root, sha):
                if not any(
                    changed == owned or changed.startswith(owned.rstrip("/") + "/")
                    for owned in owned_paths
                ):
                    offending.add(changed)
        offenders = tuple(sorted(offending))
        within_owned = not offenders

    raw_updated_at = entry.get("updated_at")
    status_stall = stall.evaluate_stall(
        latest_activity=stall.latest_of(
            last_commit_at if isinstance(last_commit_at, str) else None,
            raw_updated_at if isinstance(raw_updated_at, str) else None,
            harness_mtime,
        ),
        now=now or datetime.now(timezone.utc),
        stall_minutes=stall_minutes,
        applicable=entry.get("status") == "running",
    )

    return SubtaskView(
        subtask_id=subtask_id,
        title=_maybe(entry.get("title")),
        agent=_maybe(entry.get("agent")),
        model=_maybe(entry.get("model")),
        status_claim=_maybe(entry.get("status")),
        blocking_reason=_maybe(entry.get("blocking_reason")),
        commits=commits,
        commits_resolve=commits_resolve,
        last_commit_at=last_commit_at,
        owned_paths=owned_paths,
        within_owned_paths=within_owned,
        offending_paths=offenders,
        blocking_reason_plain=_maybe(entry.get("blocking_reason_plain")),
        summary_plain=_maybe(entry.get("summary_plain")),
        updated_at=_maybe(raw_updated_at),
        stalled=status_stall.stalled,
        stalled_for=status_stall.stalled_for,
    )


def _maybe(value: Any) -> Any:
    if value in (None, ""):
        return Unavailable("not recorded in the subtasks sidecar")
    return str(value)
