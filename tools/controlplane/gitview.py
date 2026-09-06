"""Read-only git queries. Every function takes `repo_root` explicitly.

There is no module-level default repository here, deliberately: the same class
of defect is already an open limitation in this repo
(`LIM-gate-repo-root-hardcoded`), and a control plane that is multi-project
from day one cannot afford a hidden "the repo I was imported from" fallback.

Every command is read-only. Nothing in this module writes an object, a ref, an
index entry, or a file.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class CommitMeta:
    sha: str
    short_sha: str
    author_name: str
    author_email: str
    author_date: str  # ISO-8601, strict, with offset
    commit_date: str
    subject: str


def run_git(repo_root: Path, *args: str) -> tuple[int, str]:
    """Run one git command. Returns (returncode, stdout+stderr).

    Never raises for a git-level failure: a missing ref, a path outside a
    repository, or git not being installed all come back as a nonzero code the
    caller turns into `unavailable`. A control plane that crashes on an
    unresolvable sha is less useful than one that says the sha is unresolvable.
    """
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, NotADirectoryError) as exc:
        return 127, f"git unavailable: {exc}"
    except subprocess.TimeoutExpired:
        return 124, f"git {' '.join(args)} timed out after {_TIMEOUT_SECONDS}s"
    return proc.returncode, proc.stdout + proc.stderr


def _out(repo_root: Path, *args: str) -> str | None:
    rc, out = run_git(repo_root, *args)
    return out.strip() if rc == 0 else None


def is_git_repo(repo_root: Path) -> bool:
    return repo_root.is_dir() and _out(repo_root, "rev-parse", "--git-dir") is not None


def current_head(repo_root: Path) -> str | None:
    return _out(repo_root, "rev-parse", "HEAD")


def current_branch(repo_root: Path) -> str | None:
    name = _out(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    return name or None


def remote_url(repo_root: Path, remote: str = "origin") -> str | None:
    return _out(repo_root, "remote", "get-url", remote)


def worktrees(repo_root: Path) -> tuple[str, ...]:
    out = _out(repo_root, "worktree", "list", "--porcelain")
    if out is None:
        return ()
    return tuple(line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("worktree "))


def resolve(repo_root: Path, rev: str) -> str | None:
    """Full sha for `rev`, or None if it does not resolve to a commit here."""
    if not rev:
        return None
    return _out(repo_root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")


def is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    rc, _ = run_git(repo_root, "merge-base", "--is-ancestor", ancestor, descendant)
    return rc == 0


def commit_meta(repo_root: Path, rev: str) -> CommitMeta | None:
    # %x1f is the ASCII unit separator: a subject may contain anything a human
    # types, so a printable delimiter would eventually be ambiguous.
    out = _out(repo_root, "show", "-s", "--format=%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%cI%x1f%s", rev)
    if out is None:
        return None
    parts = out.split("\x1f")
    if len(parts) != 7:
        return None
    return CommitMeta(
        sha=parts[0],
        short_sha=parts[1],
        author_name=parts[2],
        author_email=parts[3],
        author_date=parts[4],
        commit_date=parts[5],
        subject=parts[6],
    )


def files_changed(repo_root: Path, rev: str) -> tuple[str, ...]:
    out = _out(repo_root, "diff-tree", "--no-commit-id", "--name-only", "-r", rev)
    if out is None:
        return ()
    return tuple(line for line in out.splitlines() if line)


def log_shas_for_path(repo_root: Path, rel_path: str) -> tuple[str, ...]:
    """Every commit that touched `rel_path`, OLDEST first.

    Oldest-first because every consumer walks the history forward looking for
    the revision where a field changed; reversing at each call site is how the
    two halves of a diff end up swapped.
    """
    out = _out(repo_root, "log", "--format=%H", "--reverse", "--", rel_path)
    if out is None:
        return ()
    return tuple(line for line in out.splitlines() if line)


def added_commit_for_path(repo_root: Path, rel_path: str) -> str | None:
    """The commit that ADDED `rel_path` (`--diff-filter=A`), if any."""
    out = _out(
        repo_root, "log", "--format=%H", "--reverse", "--diff-filter=A", "--", rel_path
    )
    if not out:
        return None
    return out.splitlines()[0]


def file_at_revision(repo_root: Path, rev: str, rel_path: str) -> str | None:
    """`rel_path`'s content at `rev`, or None if it did not exist there."""
    rc, out = run_git(repo_root, "show", f"{rev}:{rel_path}")
    return out if rc == 0 else None


def first_commit(repo_root: Path) -> str | None:
    out = _out(repo_root, "rev-list", "--max-parents=0", "HEAD")
    if not out:
        return None
    return out.splitlines()[-1]


def paths_changed_between(repo_root: Path, base: str, head: str, rel_path: str) -> tuple[str, ...]:
    """`git diff --name-only base head -- rel_path` — empty means untouched."""
    rc, out = run_git(repo_root, "diff", "--name-only", base, head, "--", rel_path)
    if rc != 0:
        return ()
    return tuple(line for line in out.splitlines() if line)


def status_porcelain(repo_root: Path, rel_path: str) -> str | None:
    """`git status --porcelain -- rel_path`, or `None` if the query itself
    failed (a missing repo, not a real "clean"). An empty string IS clean —
    callers must distinguish it from `None`, the same rule every other
    function in this module follows."""
    return _out(repo_root, "status", "--porcelain", "--", rel_path)


def count_commits_matching_subject(repo_root: Path, pattern: str, rel_path: str) -> int:
    """How many commits touching `rel_path` have a subject matching `pattern`.

    This is the one recovery signal design.md §4 says is actually observable:
    re-gate attempts show up as `harness(gates): TASK-NNNN gated` commits.
    """
    out = _out(
        repo_root,
        "log",
        "--format=%H",
        f"--grep={pattern}",
        "--extended-regexp",
        "--",
        rel_path,
    )
    if not out:
        return 0
    return len([line for line in out.splitlines() if line])
