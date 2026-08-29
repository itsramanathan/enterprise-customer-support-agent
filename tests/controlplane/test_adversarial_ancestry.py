"""Reviewer-authored adversarial cases (directive §33) — git-ancestry edge cases.

Not written by the builder. Gate head_sha that is NOT an ancestor of HEAD, a
fabricated sha, and a sha on an orphan branch. The claim under attack: a gate
whose recorded head_sha cannot be located on the current history must never
render as fresh/VERIFIED, and must never crash.
"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from tools.controlplane import snapshot as snapshot_mod


def _task(project):
    return project.tasks[0]


def _build(repo) -> Any:
    return snapshot_mod.build_snapshot(repo_root=repo.root)


def _only_task(snap):
    proj = snap.projects[0]
    return proj.tasks[0]


def test_gate_head_sha_that_is_not_an_ancestor_is_not_fresh(make_repo) -> None:
    """head_sha points at a commit on an ORPHAN branch — a real sha, present in
    the object store, but not an ancestor of HEAD."""
    repo = make_repo("orphan")
    real = repo.commit({"src/a.py": "a\n"}, message="feat: a")

    orig = repo.git("rev-parse", "--abbrev-ref", "HEAD").strip()
    # an orphan branch: real commit, real sha, NOT an ancestor of HEAD
    repo.git("checkout", "--orphan", "sidetrack")
    orphan_sha = repo.commit({"other.py": "x\n"}, message="orphan work")
    repo.git("checkout", "-f", orig)

    repo.write_task(
        "TASK-0001",
        status="complete",
        title="orphan-gated",
        gates=repo.full_gates(head_sha=orphan_sha),
        commits=[real],
    )
    repo.commit(message="harness(gates): TASK-0001 gated")

    snap = _build(repo)
    t = _only_task(snap)
    assert t.status_derived.name not in ("VERIFIED", "SHIPPED"), (
        f"gate head_sha {orphan_sha[:7]} is not an ancestor of HEAD yet the task "
        f"rendered {t.status_derived.name}"
    )


def test_gate_head_sha_that_does_not_exist_at_all_does_not_crash(make_repo) -> None:
    """A fabricated sha — nothing in the object store. Must degrade, not raise.

    Built by writing REAL gates first and then rewriting head_sha in the YAML,
    so the fixture's own diff_sha256 helper is not asked to diff a missing sha
    (that would be a fixture crash, not a product one).
    """
    import yaml

    repo = make_repo("fabricated")
    real = repo.commit({"src/a.py": "a\n"}, message="feat: a")
    fake = "0" * 40
    repo.write_task(
        "TASK-0001",
        status="complete",
        title="fabricated-sha",
        gates=repo.full_gates(head_sha=real),
        commits=[real],
    )
    tp = repo.harness_dir / "tasks" / "TASK-0001.yaml"
    doc = yaml.safe_load(tp.read_text())
    for g in doc["gates"].values():
        g["head_sha"] = fake
        g["base_sha"] = fake
    tp.write_text(yaml.safe_dump(doc, sort_keys=False))
    repo.commit(message="harness(gates): TASK-0001 gated")

    snap = _build(repo)  # must not raise
    t = _only_task(snap)
    assert t.status_derived.name not in ("VERIFIED", "SHIPPED"), (
        f"nonexistent head_sha rendered {t.status_derived.name}"
    )


def test_commits_list_referencing_a_missing_sha_does_not_crash(make_repo) -> None:
    repo = make_repo("badcommit")
    real = repo.commit({"src/a.py": "a\n"}, message="feat: a")
    repo.write_task(
        "TASK-0001",
        status="complete",
        title="bad-commit-ref",
        gates=repo.full_gates(head_sha=real),
        commits=[real, "f" * 40],
    )
    repo.commit(message="harness(gates): TASK-0001 gated")
    snap = _build(repo)  # must not raise
    assert _only_task(snap) is not None
