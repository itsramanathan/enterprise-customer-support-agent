"""R-E (batch integration, 2026-09-05): when does a task with NO analysis file
owe one?

S2's spec made every `light`/`full` task without an analysis file blocking
`analysis.incomplete: no analysis file` — including a `status: proposed`
record committed a minute before its analysis (a transient red the S2
reviewer flagged) and TASK-0003's shape (an `abandoned` tombstone with no
commits and no tier). S3's first-impl-commit rule exempts every task with
no commits. The two rules now agree on the principle "a task that has
changed nothing owes nothing YET":

- no commits AND status in {proposed, abandoned} -> nothing owed (a
  proposal not yet started; a tombstone that never landed anything);
- >= 1 commit, or any status that claims work happened (in-progress,
  gated, verified, complete) -> `no analysis file` is reported, commits or
  not — fail-closed on a record whose status outruns its evidence.

Also folded in (advisor, merge 4): an analysis FILE that exists but does
not parse is already `record.unparseable`; S2 must not additionally claim
"no analysis file" about a file that is right there.

Every test builds its own ledger under tmp_path.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from tests.invariants._discovery import CANONICAL_CATEGORIES
from tools.harness import check

TASK_ID = "TASK-0042"


def _task(status: str, commits: list[str], **overrides: Any) -> dict[str, Any]:
    task: dict[str, Any] = {"id": TASK_ID, "phase": 2, "status": status, "commits": commits, "gates": {}}
    task.update(overrides)
    return task


def _incomplete(findings: list[check.Finding]) -> list[check.Finding]:
    return [f for f in findings if f.check_id == "analysis.incomplete"]


# --- the unit: check_analysis_completeness -----------------------------------------


def test_a_proposed_task_with_no_commits_owes_no_analysis_file_yet() -> None:
    assert _incomplete(check.check_analysis_completeness([_task("proposed", [])], {})) == []


def test_an_abandoned_tombstone_with_no_commits_owes_no_analysis_file() -> None:
    """TASK-0003's shape: abandoned, `commits: []`, no tier, no disposition.
    Nothing was ever changed under it; there is nothing to analyse."""
    assert _incomplete(check.check_analysis_completeness([_task("abandoned", [])], {})) == []


# --- through run_all: an unparseable file is not a missing file ----------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _ledger_with_unparseable_analysis(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "src").mkdir()
    (repo / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "impl")
    head = _git(repo, "rev-parse", "HEAD")

    harness_dir = repo / ".harness"
    _write_yaml(
        harness_dir / "tasks" / "SCHEMA.yaml",
        {
            "vocabularies": {
                "status": ["proposed", "in-progress", "gated", "verified", "complete", "abandoned"],
                "gate_status": ["pending", "pass", "fail", "skipped"],
                "tier": ["exempt", "cosmetic", "light", "full"],
                "gate_scope": ["full", "localized"],
                "analysis_disposition_kind": ["predates"],
            }
        },
    )
    _write_yaml(harness_dir / "tasks" / f"{TASK_ID}.yaml", _task("complete", [head], predicted_files=["src/x.py"]))
    (harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml").write_text("kind: feature\nwhy: [\n", encoding="utf-8")
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": []})
    _write_yaml(
        harness_dir / "learned" / "repo-model" / "index.yaml",
        {"discovery_categories": {category: {"present": False} for category in CANONICAL_CATEGORIES}},
    )
    (harness_dir / "attestation-paths.yaml").write_text("version: 1\npatterns: []\n", encoding="utf-8")
    return harness_dir, repo


def test_an_unparseable_analysis_file_is_reported_once_as_unparseable_not_as_missing(tmp_path: Path) -> None:
    harness_dir, repo = _ledger_with_unparseable_analysis(tmp_path)

    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())

    assert any(f.check_id == "record.unparseable" and f.blocking for f in findings), [str(f) for f in findings]
    missing = [f for f in _incomplete(findings) if "no analysis file" in f.message]
    assert missing == [], [str(f) for f in missing]


# --- the other side (guards; pass at GREEN) -------------------------------------------


def test_one_commit_makes_a_proposed_task_owe_its_analysis_file() -> None:
    findings = _incomplete(check.check_analysis_completeness([_task("proposed", ["deadbeef"])], {}))
    assert len(findings) == 1 and "no analysis file" in findings[0].message, findings


def test_a_status_that_claims_work_owes_the_file_even_with_no_commits() -> None:
    for status in ("in-progress", "gated", "verified", "complete"):
        findings = _incomplete(check.check_analysis_completeness([_task(status, [])], {}))
        assert len(findings) == 1, (status, findings)


def test_an_abandoned_task_that_did_land_commits_owes_the_file() -> None:
    findings = _incomplete(check.check_analysis_completeness([_task("abandoned", ["deadbeef"])], {}))
    assert len(findings) == 1, findings


def test_s3_agrees_a_no_commit_task_is_not_judged(tmp_path: Path) -> None:
    """The other rule of the pair: S3's entailment has nothing to anchor on
    without commits and stays silent for every status."""
    for status in ("proposed", "abandoned", "complete"):
        harness_dir = tmp_path / status / ".harness"
        harness_dir.mkdir(parents=True)
        findings = check.check_analysis_attested_before_impl(
            [_task(status, [], agent="impl")], harness_dir, repo_root=tmp_path / status
        )
        assert findings == [], (status, [str(f) for f in findings])
