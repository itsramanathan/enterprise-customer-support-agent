"""[S8] M3 — `commits:` chain derivation, WARN-level.

Fix 04 (`check_commit_anchors`) validates each `commits:` ENTRY of a
`verified`/`complete` task; nothing validates the LIST against git, and
three mechanical failures were paid for the hand-maintained list (the
carry-forwards). The S8 derivation (2026-09-04, at 64ef3d8) tried to find
ONE rule that reproduces all 15 historical lists — `rev-list` over the
gate range, first-parent or not; the task's own span `commits[0]^..
commits[-1]`; the span filtered by subject / by ledger-only / by declared
file set — and none reproduces more than the six contiguous lists
(0001, 0005–0009). Per the unit spec that means NOTHING blocking lands:
no `commits.chain_mismatch`, no `--sync-commits` writer. What lands is a
WARN, `commits.chain_unverified`, naming the commits inside the task's own
span that the list omits, so the drift is at least visible.

Every test drives `check.run_all` over a throwaway `.harness` + git repo
built in `tmp_path` (the run_all-over-fixture pattern of test_check.py) —
never the real ledger — and filters for this check's finding id, so the
RED commit fails on an assertion, not on an AttributeError.
"""
from __future__ import annotations

import inspect
import subprocess
from pathlib import Path

import yaml

from tools.harness import check

CHECK_ID = "commits.chain_unverified"

SCHEMA_FIXTURE = {
    "vocabularies": {
        "status": ["proposed", "retrieved", "in-progress", "gated", "verified", "complete", "abandoned"],
        "gate_status": ["pending", "pass", "fail", "skipped"],
    }
}


def _git(args: list[str], cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(exist_ok=True)
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)


def _commit(repo: Path, rel: str, message: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{message}\n")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", message], repo)
    return _git(["rev-parse", "HEAD"], repo)


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _task(commits: list[str], **overrides: object) -> dict:
    task: dict = {
        "id": "TASK-9999",
        "phase": 1,
        "status": "complete",
        "predicted_files": ["src/a.py"],
        "gates": {},
        "commits": commits,
    }
    task.update(overrides)
    return task


def _chain_findings(repo: Path, task: dict) -> list[check.Finding]:
    """Writes the fixture ledger INSIDE the throwaway repo (untracked — the
    commits under test are already made) and runs the whole of run_all
    with repo_root=repo, returning only this check's findings. Other
    checks will report on the deliberately minimal fixture; they are not
    what these tests assert on."""
    harness_dir = repo / ".harness"
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", SCHEMA_FIXTURE)
    _write_yaml(harness_dir / "tasks" / f"{task['id']}.yaml", task)
    _write_yaml(
        harness_dir / "kickoff.yaml",
        {"project": "fixture", "phases": [{"id": 1, "name": "Phase 1", "status": "in-progress"}]},
    )
    (harness_dir / "attestation-paths.yaml").write_text(
        "version: 1\npatterns:\n  - '^docs/dreams/[^/]+\\.md$'\n", encoding="utf-8"
    )
    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    return [f for f in findings if f.check_id == CHECK_ID]


def _three_commit_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    """seed → c1 (code) → c2 (ledger-only, under .harness/) → c3 (code)."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    _commit(repo, "README.md", "seed")
    c1 = _commit(repo, "src/a.py", "test(TASK-9999): RED")
    c2 = _commit(repo, ".harness/tasks/TASK-9999.yaml", "harness(TASK-9999): running (ledger-only)")
    c3 = _commit(repo, "src/a.py", "fix(TASK-9999): GREEN")
    return repo, c1, c2, c3


# --- the finding ----------------------------------------------------------------


def test_span_commit_missing_from_list_is_a_warn_naming_it(tmp_path: Path) -> None:
    """TASK-0010's actual shape in miniature: the recorded list skips a
    ledger-only commit that sits inside its own span. The chain cannot be
    confirmed mechanically, so the omission is reported — as a WARN, with
    the omitted sha and its classification — never as a FAIL."""
    repo, c1, c2, c3 = _three_commit_repo(tmp_path)

    findings = _chain_findings(repo, _task([c1, c3]))

    assert len(findings) == 1, findings
    finding = findings[0]
    assert finding.record == "TASK-9999"
    assert finding.blocking is False
    assert c2[:12] in finding.message
    assert "ledger-only" in finding.message
    assert "1 of 3" in finding.message


def test_non_ledger_omission_is_reported_ahead_of_ledger_only(tmp_path: Path) -> None:
    """The actionable signal is a CODE commit the list omits (TASK-0015's
    three, TASK-0016's side-branch RED/GREEN) — it leads the message and
    is counted separately from ledger-only omissions."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    _commit(repo, "README.md", "seed")
    c1 = _commit(repo, "src/a.py", "RED")
    c2 = _commit(repo, "src/b.py", "unrecorded code commit")
    c3 = _commit(repo, ".harness/tasks/TASK-9999.yaml", "ledger-only")
    c4 = _commit(repo, "src/a.py", "GREEN")

    findings = _chain_findings(repo, _task([c1, c4]))

    assert len(findings) == 1
    message = findings[0].message
    assert "2 of 4" in message
    assert message.index(c2[:12]) < message.index(c3[:12])
    assert "1 non-ledger" in message and "1 ledger-only" in message


def test_contiguous_list_equal_to_its_span_produces_no_finding(tmp_path: Path) -> None:
    """The six contiguous historical lists (0001, 0005–0009) ARE their own
    span — nothing to report."""
    repo, c1, c2, c3 = _three_commit_repo(tmp_path)

    assert _chain_findings(repo, _task([c1, c2, c3])) == []


def test_the_finding_is_never_blocking(tmp_path: Path) -> None:
    """The unit spec's fallback: with no derivation rule that reproduces
    history, the check may REPORT but never FAIL. Mutating the Finding to
    blocking=True must fail this test (and run_all's exit code would turn
    CI red on eight historical tasks)."""
    repo, c1, _c2, c3 = _three_commit_repo(tmp_path)

    findings = _chain_findings(repo, _task([c1, c3]))

    assert findings and all(f.blocking is False for f in findings)


# --- scope: fix 04 owns the entry-level defects; this check stays quiet there ------


def test_not_checked_unless_verified_or_complete(tmp_path: Path) -> None:
    repo, c1, _c2, c3 = _three_commit_repo(tmp_path)
    for status in ("proposed", "retrieved", "in-progress", "gated", "abandoned"):
        assert _chain_findings(repo, _task([c1, c3], status=status)) == [], status


def test_commits_disposition_task_is_not_checked(tmp_path: Path) -> None:
    """TASK-0002's shape: no list at all, explained by a disposition —
    there is no chain to derive."""
    repo, _c1, _c2, _c3 = _three_commit_repo(tmp_path)
    disposition = {
        "kind": "migrated",
        "reason": "never recorded",
        "owner": "repo-owner",
        "recorded_at": "2026-08-26",
    }

    assert _chain_findings(repo, _task([], commits_disposition=disposition)) == []


def test_unresolvable_or_unordered_entries_are_left_to_fix_04(tmp_path: Path) -> None:
    """Both are already blocking `commits.unresolvable` / `commits.unordered`
    from check_commit_anchors — a second finding on the same defect would be
    noise, and a span cannot be derived from them anyway."""
    repo, c1, _c2, c3 = _three_commit_repo(tmp_path)

    assert _chain_findings(repo, _task([c1, "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"])) == []
    assert _chain_findings(repo, _task([c3, c1])) == []


def test_single_commit_list_is_its_own_span(tmp_path: Path) -> None:
    """A one-entry list (TASK-0007-style minimal tasks have two; one is the
    degenerate case) spans exactly itself."""
    repo, c1, _c2, _c3 = _three_commit_repo(tmp_path)

    assert _chain_findings(repo, _task([c1])) == []


def test_root_commit_as_first_entry_does_not_crash(tmp_path: Path) -> None:
    """`commits[0]^` does not resolve when commits[0] is the root commit;
    the span must fall back to everything reachable from commits[-1]."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    root = _commit(repo, "src/a.py", "root is the first impl commit")
    skipped = _commit(repo, "src/b.py", "skipped")
    last = _commit(repo, "src/a.py", "last")

    findings = _chain_findings(repo, _task([root, last]))

    assert len(findings) == 1 and skipped[:12] in findings[0].message


# --- registration ------------------------------------------------------------------


def test_check_commit_chain_is_registered_in_run_all() -> None:
    """Structural twin of the run_all-driven tests above (which are the
    behavioural proof that registration matters — unregister the check and
    every one of them fails): the function must be a named, append-only
    check in run_all, right after check_commit_anchors, whose entry-level
    findings it defers to."""
    source = inspect.getsource(check.run_all)
    assert "check_commit_chain(" in source
    assert source.index("check_commit_anchors(") < source.index("check_commit_chain(")
