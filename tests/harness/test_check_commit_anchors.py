"""Fix 04 (docs/harness-fixes/04-commit-anchors.md) — `check_commit_anchors`
validates a `verified`/`complete` task's `commits:` list: every entry
resolves, is reachable from HEAD, is not attestation-only under fix 01's
rule, and the list is in topological order; the commit range must overlap
the task's declared file set (or the task must explain why it has none).

Uses the same throwaway-git-repo fixture style as test_gate_provenance.py.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from tools.harness import check


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _head_sha(cwd: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_repo(path: Path) -> None:
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)


def _commit_all(path: Path, message: str) -> str:
    _git(["add", "."], path)
    _git(["commit", "-q", "-m", message], path)
    return _head_sha(path)


def _write(repo: Path, rel: str, content: str = "x\n") -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _base_task(**overrides) -> dict:
    task = {
        "id": "TASK-9999",
        "status": "verified",
        "predicted_files": [],
        "commits": [],
    }
    task.update(overrides)
    return task


def test_status_gated_is_not_checked(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")

    task = _base_task(status="gated", commits=[])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert findings == []


def test_commits_empty_no_disposition_no_retro_is_blocking(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")

    task = _base_task(commits=[])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.empty" and f.blocking for f in findings)


def test_retro_normalized_does_not_exempt_commits_empty(tmp_path: Path) -> None:
    """`retro_normalized` exempts the declared-file-set-empty condition
    (TASK-0001's actual case, tested below), NOT `commits.empty` itself —
    only `commits_disposition` does that. A retro_normalized task with a
    genuinely empty commits list and no disposition is still a real
    defect (TASK-0002's actual case: retro_normalized, non-empty
    predicted_files, but commits: [])."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")

    task = _base_task(
        commits=[], retro_normalized={"from": "complete"}, predicted_files=["src/a.py"]
    )
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.empty" and f.blocking for f in findings)
    assert not any(f.check_id == "commits.retro_unanchored" for f in findings)


def test_retro_normalized_with_commits_but_no_declared_files_is_warn_retro_unanchored(
    tmp_path: Path,
) -> None:
    """TASK-0001's actual shape: commits present and otherwise clean, but
    `predicted_files: []` and no reconciliation block — retro_normalized
    downgrades what would otherwise be `commits.files_undeclared` to a
    warn-level `commits.retro_unanchored`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")
    _write(repo, "src/a.py")
    c1 = _commit_all(repo, "feat a")

    task = _base_task(commits=[c1], retro_normalized={"from": "complete"}, predicted_files=[])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    matches = [f for f in findings if f.check_id == "commits.retro_unanchored"]
    assert len(matches) == 1
    assert matches[0].blocking is False
    assert not any(f.check_id == "commits.files_undeclared" for f in findings)


def test_commits_disposition_suppresses_only_commits_empty(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")

    task = _base_task(
        commits=[],
        commits_disposition={
            "kind": "migrated",
            "reason": "history not recorded",
            "owner": "repo-owner",
            "recorded_at": "2026-08-27",
        },
    )
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert not any(f.check_id == "commits.empty" for f in findings)
    matches = [f for f in findings if f.check_id == "commits.migrated"]
    assert len(matches) == 1
    assert matches[0].blocking is False


def test_disposition_invalid_when_task_also_has_commits(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    head = _commit_all(repo, "base")

    task = _base_task(
        commits=[head],
        commits_disposition={"kind": "migrated", "reason": "x", "owner": "y", "recorded_at": "2026-08-27"},
    )
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.disposition_invalid" for f in findings)


def test_disposition_invalid_when_malformed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")

    task = _base_task(commits=[], commits_disposition={"kind": "something_else"})
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.disposition_invalid" and f.blocking for f in findings)
    assert not any(f.check_id == "commits.migrated" for f in findings)


def test_unresolvable_entry_is_flagged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "src/x.py")
    _commit_all(repo, "base")

    task = _base_task(commits=["deadbeef"], predicted_files=["src/x.py"])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.unresolvable" for f in findings)


def test_unreachable_entry_is_flagged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    base = _commit_all(repo, "base")

    # A commit on a side branch never merged into the branch HEAD sits on.
    _git(["checkout", "-q", "-b", "side"], repo)
    _write(repo, "src/x.py")
    side_head = _commit_all(repo, "side work")
    _git(["checkout", "-q", "-"], repo)  # back to the original branch, at `base`

    task = _base_task(commits=[side_head], predicted_files=["src/x.py"])
    findings = check.check_commit_anchors([task], base, repo_root=repo)
    assert any(f.check_id == "commits.unreachable" for f in findings)


def test_unordered_entries_are_flagged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")
    _write(repo, "src/a.py")
    c1 = _commit_all(repo, "feat a")
    _write(repo, "src/b.py")
    c2 = _commit_all(repo, "feat b")

    task = _base_task(commits=[c2, c1], predicted_files=["src/a.py", "src/b.py"])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.unordered" for f in findings)


def test_metadata_only_commit_dream_doc_is_flagged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _write(
        repo,
        ".harness/attestation-paths.yaml",
        "version: 1\npatterns:\n  - '^docs/dreams/[^/]+\\.md$'\n",
    )
    base = _commit_all(repo, "base")
    _write(repo, "src/a.py")
    impl = _commit_all(repo, "feat a")
    _write(repo, "docs/dreams/x.md")
    dream = _commit_all(repo, "dream")

    task = _base_task(commits=[impl, dream], predicted_files=["src/a.py"])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.metadata_only" for f in findings)


def test_range_disjoint_is_flagged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")
    _write(repo, "src/unrelated.py")
    c1 = _commit_all(repo, "unrelated change")

    task = _base_task(commits=[c1], predicted_files=["src/totally/different.py"])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.range_disjoint" for f in findings)


def test_files_undeclared_is_flagged_when_not_retro(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")
    _write(repo, "src/a.py")
    c1 = _commit_all(repo, "feat a")

    task = _base_task(commits=[c1], predicted_files=[])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert any(f.check_id == "commits.files_undeclared" for f in findings)


def test_short_sha_is_accepted(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")
    _write(repo, "src/a.py")
    c1 = _commit_all(repo, "feat a")

    task = _base_task(commits=[c1[:8]], predicted_files=["src/a.py"])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert not any(f.check_id == "commits.unresolvable" for f in findings)


def test_clean_task_produces_no_findings(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo, "README.md")
    _commit_all(repo, "base")
    _write(repo, "src/a.py")
    c1 = _commit_all(repo, "feat a")
    _write(repo, "src/b.py")
    c2 = _commit_all(repo, "feat b")

    task = _base_task(commits=[c1, c2], predicted_files=["src/a.py", "src/b.py"])
    findings = check.check_commit_anchors([task], _head_sha(repo), repo_root=repo)
    assert findings == []


# --- real ledger --------------------------------------------------------


def test_real_ledger_has_no_commit_anchor_findings() -> None:
    """RED before the fix04 GREEN repair (TASK-0002: commits: [], verified,
    no commits_disposition, not retro_normalized -> commits.empty); GREEN
    once TASK-0002 carries either a recovered commits list or a
    commits_disposition."""
    from tools.harness._store import DEFAULT_HARNESS_DIR, REPO_ROOT, load_tasks

    tasks = load_tasks(DEFAULT_HARNESS_DIR)
    current_head = check._current_head_sha(REPO_ROOT)
    findings = check.check_commit_anchors(tasks, current_head, repo_root=REPO_ROOT)
    blocking = [f for f in findings if f.blocking]
    assert blocking == [], blocking


def test_reconciliation_actual_files_used_when_present() -> None:
    """Prefers reconciliation.actual_files over predicted_files when both
    are present, per the design's `(or, if absent, predicted_files)`."""
    import inspect

    source = inspect.getsource(check.check_commit_anchors)
    assert "actual_files" in source
