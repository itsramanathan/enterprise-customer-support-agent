"""Fix 16 U5 (docs/harness-fixes/16-analysis-before-change.md §4) —
`impact.sites` is authoritative, `predicted_files` is derived:

- `check.check_predicted_files_drift`: blocking
  `analysis.predicted_files_drift <TASK>` when a task has an analysis and
  `sorted(task.predicted_files) != sorted(analysis.in_scope_paths(doc))`;
  `analysis_disposition: predates` skips.
- `retrieve.reconcile` additionally reports `unpredicted_sites` (actual
  files no in-scope site covers) and `untouched_sites` (in-scope sites
  the diff never touched) — only when an analysis file exists; the block
  is otherwise unchanged.

Fixture trees in tmp_path only; never the real ledger.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from tools.harness import check, retrieve
from tools.harness._store import write_yaml_atomic

TASK_ID = "TASK-0088"


def _harness(tmp_path: Path) -> Path:
    harness_dir = tmp_path / ".harness"
    (harness_dir / "tasks").mkdir(parents=True)
    return harness_dir


def _write_analysis(harness_dir: Path, in_scope: list[Any], out_of_scope: tuple[str, ...] = ()) -> None:
    sites: list[dict[str, Any]] = [{"path": p, "role": "primary", "in_scope": True} for p in in_scope]
    sites += [{"path": p, "role": "sibling", "in_scope": False, "reason": "not this task"} for p in out_of_scope]
    doc = {
        "id": TASK_ID,
        "tier": "full",
        "kind": "feature",
        "why": {"statement": "why", "evidence": [], "reproduction": None},
        "class": "the class",
        "impact": {
            "sites": sites,
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0001"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "the strategy",
        "reviewer_attestation": {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
    }
    write_yaml_atomic(harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml", doc)


def _task(predicted: list[str], **overrides: Any) -> dict[str, Any]:
    task: dict[str, Any] = {"id": TASK_ID, "status": "in-progress", "predicted_files": predicted}
    task.update(overrides)
    return task


def _drift(findings: list[check.Finding]) -> list[check.Finding]:
    return [f for f in findings if f.check_id == "analysis.predicted_files_drift"]


# --- check.py rule ----------------------------------------------------------------


def test_predicted_files_equal_to_in_scope_sites_is_clean_regardless_of_order(tmp_path: Path) -> None:
    harness_dir = _harness(tmp_path)
    _write_analysis(harness_dir, ["src/b.py", "src/a.py"], out_of_scope=("src/z.py",))

    assert _drift(check.check_predicted_files_drift([_task(["src/a.py", "src/b.py"])], harness_dir)) == []


def test_predicted_files_missing_a_site_or_carrying_an_extra_is_blocking(tmp_path: Path) -> None:
    harness_dir = _harness(tmp_path)
    _write_analysis(harness_dir, ["src/a.py", "src/b.py"])

    findings = _drift(check.check_predicted_files_drift([_task(["src/a.py", "src/extra.py"])], harness_dir))
    assert len(findings) == 1
    assert findings[0].blocking and findings[0].record == TASK_ID
    assert "src/b.py" in findings[0].message and "src/extra.py" in findings[0].message


def test_out_of_scope_sites_do_not_belong_in_predicted_files(tmp_path: Path) -> None:
    harness_dir = _harness(tmp_path)
    _write_analysis(harness_dir, ["src/a.py"], out_of_scope=("src/z.py",))

    assert len(_drift(check.check_predicted_files_drift([_task(["src/a.py", "src/z.py"])], harness_dir))) == 1


def test_predates_disposition_and_no_analysis_file_are_silent(tmp_path: Path) -> None:
    harness_dir = _harness(tmp_path)
    assert check.check_predicted_files_drift([_task(["src/a.py"])], harness_dir) == []
    _write_analysis(harness_dir, ["src/a.py", "src/b.py"])
    task = _task(["src/a.py"], analysis_disposition={"kind": "predates", "reason": "landed before fix16 U3"})
    assert check.check_predicted_files_drift([task], harness_dir) == []


# --- retrieve.py reconcile against sites -----------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _scripted_range(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "backend").mkdir()
    (repo / "backend" / "seed.py").write_text("# seed\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "backend" / "seed.py").write_text("# changed\n", encoding="utf-8")
    (repo / "backend" / "config.py").write_text("# new\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "touch seed and config")
    return repo, base, _git(repo, "rev-parse", "HEAD")


def test_reconcile_reports_unpredicted_and_untouched_sites_when_an_analysis_exists(tmp_path: Path) -> None:
    repo, base, head = _scripted_range(tmp_path)
    harness_dir = _harness(tmp_path)
    task_path = harness_dir / "tasks" / f"{TASK_ID}.yaml"
    write_yaml_atomic(task_path, {"id": TASK_ID, "predicted_files": ["backend/seed.py"], "contracts_touched": []})
    _write_analysis(harness_dir, ["backend/seed.py", "backend/never_touched.py"], out_of_scope=("backend/config.py",))

    block = retrieve.reconcile(harness_dir, repo_root=repo, task_id=TASK_ID, range_spec=f"{base}..{head}")

    assert "unpredicted_sites" in block and "untouched_sites" in block
    # config.py was touched but is only an OUT-of-scope site -> not covered.
    assert block["unpredicted_sites"] == ["backend/config.py"]
    assert block["untouched_sites"] == ["backend/never_touched.py"]
    # the pre-existing keys are unchanged
    assert block["unpredicted"] == ["backend/config.py"]
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["reconciliation"]["unpredicted_sites"] == ["backend/config.py"]
    assert written["reconciliation"]["untouched_sites"] == ["backend/never_touched.py"]


def test_reconcile_block_shape_is_unchanged_without_an_analysis(tmp_path: Path) -> None:
    repo, base, head = _scripted_range(tmp_path)
    harness_dir = _harness(tmp_path)
    write_yaml_atomic(
        harness_dir / "tasks" / f"{TASK_ID}.yaml",
        {"id": TASK_ID, "predicted_files": ["backend/seed.py"], "contracts_touched": []},
    )

    block = retrieve.reconcile(harness_dir, repo_root=repo, task_id=TASK_ID, range_spec=f"{base}..{head}")

    assert set(block) == {
        "predicted_files",
        "actual_files",
        "unpredicted",
        "predicted_contracts",
        "actual_contracts",
        "unpredicted_contracts",
        "ran_at",
    }


def test_reconcile_refuses_before_writing_when_the_analysis_cannot_be_loaded_faithfully(tmp_path: Path) -> None:
    """Fix 03 §5 / fix 06: a duplicate key in the analysis file must surface
    as `DuplicateKeyError` BEFORE the single write — the task record stays
    byte-identical."""
    repo, base, head = _scripted_range(tmp_path)
    harness_dir = _harness(tmp_path)
    task_path = harness_dir / "tasks" / f"{TASK_ID}.yaml"
    write_yaml_atomic(task_path, {"id": TASK_ID, "predicted_files": [], "contracts_touched": []})
    before = task_path.read_text(encoding="utf-8")
    (harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml").write_text("id: a\nid: b\n", encoding="utf-8")

    from tools.harness._yaml import DuplicateKeyError

    try:
        retrieve.reconcile(harness_dir, repo_root=repo, task_id=TASK_ID, range_spec=f"{base}..{head}")
    except DuplicateKeyError:
        pass
    else:
        raise AssertionError("reconcile wrote over a task whose analysis could not be loaded faithfully")
    assert task_path.read_text(encoding="utf-8") == before


# --- review round 2: one malformed site path must not abort the whole check -------


def test_a_non_string_site_path_is_reported_not_a_crash(tmp_path: Path) -> None:
    """Reviewer's repro: `path: 123` (an unquoted numeric path) used to raise
    TypeError inside `sorted(in_scope_paths(...))` — one malformed analysis
    file killed `python3 -m tools.harness.check` and hid every other
    finding (fix 03's failure mode). It must be a finding on THIS task."""
    harness_dir = _harness(tmp_path)
    _write_analysis(harness_dir, [123, "src/x.py"])

    findings = _drift(check.check_predicted_files_drift([_task(["src/x.py"])], harness_dir))
    assert len(findings) == 1 and findings[0].blocking
    assert "123" in findings[0].message


def test_reconcile_survives_a_non_string_site_path(tmp_path: Path) -> None:
    repo, base, head = _scripted_range(tmp_path)
    harness_dir = _harness(tmp_path)
    write_yaml_atomic(harness_dir / "tasks" / f"{TASK_ID}.yaml", {"id": TASK_ID, "predicted_files": [], "contracts_touched": []})
    _write_analysis(harness_dir, [123, "backend/seed.py", "backend/never.py"])

    block = retrieve.reconcile(harness_dir, repo_root=repo, task_id=TASK_ID, range_spec=f"{base}..{head}", dry_run=True)
    assert block["untouched_sites"] == ["123", "backend/never.py"]


# --- review round 3: a malformed analysis is a finding on ITS task, never a crash --

OTHER_ID = "TASK-0089"


def _write_raw(harness_dir: Path, task_id: str, doc: Any) -> None:
    write_yaml_atomic(harness_dir / "tasks" / f"{task_id}.analysis.yaml", doc)


def _malformed_doc(task_id: str, **overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "id": task_id,
        "tier": "full",
        "kind": "feature",
        "why": {"statement": "why", "evidence": [], "reproduction": None},
        "class": "the class",
        "impact": {"sites": [], "contracts": [], "invariants_affected": [], "adrs": ["ADR-0001"], "sole_instance": False, "sole_instance_reason": None},
        "strategy": "the strategy",
        "reviewer_attestation": {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
    }
    doc.update(overrides)
    return doc


def _malformed(findings: list[check.Finding]) -> list[check.Finding]:
    return [f for f in findings if f.check_id == "analysis.malformed"]


def test_a_non_mapping_impact_is_blocking_on_this_task_even_when_predicted_files_is_empty(tmp_path: Path) -> None:
    """`impact: [1]` used to raise AttributeError out of in_scope_paths.
    With `predicted_files: []` the derived list is also empty, so the drift
    rule alone would be silent — the SHAPE defect must be its own blocking
    finding, not an accident of drift."""
    harness_dir = _harness(tmp_path)
    for impact in ([1], 5, "x"):
        _write_raw(harness_dir, TASK_ID, _malformed_doc(TASK_ID, impact=impact))
        findings = check.check_predicted_files_drift([_task([])], harness_dir)
        malformed = _malformed(findings)
        assert len(malformed) == 1 and malformed[0].blocking and malformed[0].record == TASK_ID, [str(f) for f in findings]
        assert "impact" in malformed[0].message and "field_not_mapping" in malformed[0].message


def test_a_non_mapping_document_is_blocking(tmp_path: Path) -> None:
    harness_dir = _harness(tmp_path)
    _write_raw(harness_dir, TASK_ID, ["a", "b"])
    malformed = _malformed(check.check_predicted_files_drift([_task([])], harness_dir))
    assert len(malformed) == 1 and malformed[0].blocking and malformed[0].record == TASK_ID
    assert "document_not_mapping" in malformed[0].message


def test_a_malformed_analysis_does_not_hide_another_tasks_drift(tmp_path: Path) -> None:
    harness_dir = _harness(tmp_path)
    _write_raw(harness_dir, TASK_ID, _malformed_doc(TASK_ID, impact="x"))
    _write_raw(harness_dir, OTHER_ID, _malformed_doc(OTHER_ID, impact={"sites": [{"path": "src/b.py", "role": "primary", "in_scope": True}], "adrs": ["ADR-0001"]}))

    findings = check.check_predicted_files_drift([_task([]), _task(["src/a.py"], id=OTHER_ID)], harness_dir)
    assert [f.record for f in _malformed(findings)] == [TASK_ID]
    drift = _drift(findings)
    assert [f.record for f in drift] == [OTHER_ID], [str(f) for f in findings]
    assert "src/b.py" in drift[0].message and "src/a.py" in drift[0].message


def test_reconcile_survives_a_non_mapping_impact(tmp_path: Path) -> None:
    repo, base, head = _scripted_range(tmp_path)
    harness_dir = _harness(tmp_path)
    write_yaml_atomic(harness_dir / "tasks" / f"{TASK_ID}.yaml", {"id": TASK_ID, "predicted_files": [], "contracts_touched": []})
    _write_raw(harness_dir, TASK_ID, _malformed_doc(TASK_ID, impact=5))

    block = retrieve.reconcile(harness_dir, repo_root=repo, task_id=TASK_ID, range_spec=f"{base}..{head}", dry_run=True)
    assert block["untouched_sites"] == []
    assert block["unpredicted_sites"] == ["backend/config.py", "backend/seed.py"]


def test_scalar_predicted_files_is_a_finding_not_a_crash(tmp_path: Path) -> None:
    """Reviewer NB-4: `predicted_files: 7` raised TypeError iterating an int."""
    harness_dir = _harness(tmp_path)
    _write_analysis(harness_dir, ["src/a.py"])
    for predicted in (7, "src/a.py", {"a": 1}):
        findings = _drift(check.check_predicted_files_drift([_task([], predicted_files=predicted)], harness_dir))
        assert len(findings) == 1 and findings[0].blocking, predicted
        assert "not a list" in findings[0].message, findings[0].message


def test_an_empty_analysis_file_is_blocking(tmp_path: Path) -> None:
    harness_dir = _harness(tmp_path)
    (harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml").write_text("", encoding="utf-8")
    malformed = _malformed(check.check_predicted_files_drift([_task([])], harness_dir))
    assert len(malformed) == 1 and malformed[0].blocking and malformed[0].record == TASK_ID
    assert "document_not_mapping" in malformed[0].message


def test_analysis_malformed_is_reported_once_across_s4_and_s5(tmp_path: Path) -> None:
    """S5 (every task with an analysis file) is the ONE reporter of
    `analysis.malformed`; S4 (verified/complete only) reads the same
    coerced document but does not report the shape again — run_all would
    otherwise print the same finding twice for a complete task (house
    rule: one finding, one owner)."""
    repo, base, head = _scripted_range(tmp_path)
    harness_dir = repo / ".harness"
    (harness_dir / "tasks").mkdir(parents=True)
    _write_raw(harness_dir, TASK_ID, _malformed_doc(TASK_ID, impact="x"))
    task = _task([], status="complete", commits=[head])

    both = check.check_analysis_sites_touched([task], harness_dir, repo_root=repo) + check.check_predicted_files_drift(
        [task], harness_dir
    )
    assert [f.record for f in _malformed(both)] == [TASK_ID], [str(f) for f in both]
    assert _malformed(check.check_analysis_sites_touched([task], harness_dir, repo_root=repo)) == []
