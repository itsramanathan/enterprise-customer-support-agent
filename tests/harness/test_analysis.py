"""tools/harness/analysis.py: `new` / `lint` / `sync` over
`.harness/tasks/TASK-NNNN.analysis.yaml`, per `.harness/tasks/
ANALYSIS-SCHEMA.yaml` (fix 16 U1, docs/harness-fixes/16-analysis-before-
change.md).

`new` writes a placeholder skeleton for a task's analysis file (refusing
for cosmetic/exempt tiers, and refusing if the file already exists).
`lint` finds incompleteness — placeholders, empty prose blocks, missing
site reasons, tier/kind mismatches, hand-written attestations. `sync`
derives the owning task's `predicted_files` from in-scope `impact.sites`
and writes it back through the round-trip writer, preserving comments.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import analysis
from tools.harness._yaml import load_roundtrip, load_strict_file


def _harness_dir(tmp_path: Path) -> Path:
    d = tmp_path / ".harness"
    (d / "tasks").mkdir(parents=True)
    return d


def _write_task(harness_dir: Path, task_id: str, **overrides) -> Path:
    path = harness_dir / "tasks" / f"{task_id}.yaml"
    body = {
        "id": task_id,
        "phase": 2,
        "title": "a task",
        "status": "proposed",
        "predicted_files": overrides.pop("predicted_files", []),
    }
    body.update(overrides)
    import yaml as _pyyaml

    path.write_text(_pyyaml.safe_dump(body, sort_keys=False))
    return path


def _analysis_path(harness_dir: Path, task_id: str) -> Path:
    return harness_dir / "tasks" / f"{task_id}.analysis.yaml"


def _valid_full_analysis(task_id: str = "TASK-0004", **overrides) -> dict:
    doc = {
        "id": task_id,
        "tier": "full",
        "kind": "feature",
        "why": {
            "statement": "the retry loop never backs off, hammering a downed dependency",
            "evidence": ["docs/harness-fixes/16-analysis-before-change.md"],
            "reproduction": None,
        },
        "class": "every outbound retry loop must use exponential backoff",
        "impact": {
            "sites": [
                {"path": "tools/harness/review.py", "role": "primary", "in_scope": True},
            ],
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0012"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "route every retry loop through one shared backoff helper",
        "reviewer_attestation": {
            "reviewer": None,
            "head_sha": None,
            "agreed": None,
            "notes": None,
        },
        "created_at": "2026-08-27T00:00:00Z",
        "updated_at": "2026-08-27T00:00:00Z",
    }
    for key, value in overrides.items():
        doc[key] = value
    return doc


def _write_analysis(harness_dir: Path, task_id: str, doc: dict) -> Path:
    path = _analysis_path(harness_dir, task_id)
    from tools.harness._store import write_yaml_atomic

    write_yaml_atomic(path, doc)
    return path


# --------------------------------------------------------------------------
# new
# --------------------------------------------------------------------------


def test_new_writes_a_placeholder_skeleton(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004")

    rc = analysis.main(["new", "TASK-0004", "--tier", "full", "--kind", "feature", "--harness-dir", str(harness_dir)])
    assert rc == 0

    path = _analysis_path(harness_dir, "TASK-0004")
    assert path.exists()
    doc = load_strict_file(path)
    assert doc["id"] == "TASK-0004"
    assert doc["tier"] == "full"
    assert doc["kind"] == "feature"
    assert "PLACEHOLDER" in doc["why"]["statement"]
    assert "PLACEHOLDER" in doc["class"]
    assert doc["reviewer_attestation"]["reviewer"] is None


def test_new_refuses_if_file_already_exists(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004")
    _write_analysis(harness_dir, "TASK-0004", _valid_full_analysis())

    rc = analysis.main(["new", "TASK-0004", "--tier", "full", "--kind", "feature", "--harness-dir", str(harness_dir)])
    assert rc != 0


@pytest.mark.parametrize("tier", ["cosmetic", "exempt"])
def test_new_refuses_for_cosmetic_and_exempt_tiers(tmp_path, tier):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004")

    rc = analysis.main(["new", "TASK-0004", "--tier", tier, "--kind", "feature", "--harness-dir", str(harness_dir)])
    assert rc != 0
    assert not _analysis_path(harness_dir, "TASK-0004").exists()


def test_new_defect_kind_forces_full_tier(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004")

    rc = analysis.main(["new", "TASK-0004", "--kind", "defect", "--harness-dir", str(harness_dir)])
    assert rc == 0
    doc = load_strict_file(_analysis_path(harness_dir, "TASK-0004"))
    assert doc["tier"] == "full"
    assert doc["kind"] == "defect"


# --------------------------------------------------------------------------
# lint
# --------------------------------------------------------------------------


def test_lint_clean_full_analysis_has_no_findings(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004")
    _write_analysis(harness_dir, "TASK-0004", _valid_full_analysis())

    rc = analysis.main(["lint", "TASK-0004", "--harness-dir", str(harness_dir)])
    assert rc == 0


def test_lint_placeholder_field_is_a_finding(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004")
    doc = _valid_full_analysis()
    doc["why"]["statement"] = "PLACEHOLDER — fill this in"
    _write_analysis(harness_dir, "TASK-0004", doc)

    findings = analysis.lint_analysis(doc)
    assert any(f.code == "placeholder_field" for f in findings)


def test_lint_empty_class_block_is_a_finding(tmp_path):
    doc = _valid_full_analysis()
    doc["class"] = "   "
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "empty_block" and "class" in f.message for f in findings)


def test_lint_empty_sites_without_sole_instance_is_a_finding():
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = []
    doc["impact"]["sole_instance"] = False
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "sites_empty" for f in findings)


def test_lint_empty_sites_with_sole_instance_and_reason_is_fine():
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = []
    doc["impact"]["sole_instance"] = True
    doc["impact"]["sole_instance_reason"] = "only one place this class lives"
    findings = analysis.lint_analysis(doc)
    assert not any(f.code == "sites_empty" for f in findings)


def test_lint_sole_instance_true_without_reason_is_a_finding():
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = []
    doc["impact"]["sole_instance"] = True
    doc["impact"]["sole_instance_reason"] = None
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "sole_instance_without_reason" for f in findings)


def test_lint_in_scope_false_without_reason_is_a_finding():
    doc = _valid_full_analysis()
    doc["impact"]["sites"].append({"path": "tools/harness/gate.py", "role": "sibling", "in_scope": False})
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "site_out_of_scope_without_reason" for f in findings)


def test_lint_in_scope_false_with_reason_is_fine():
    doc = _valid_full_analysis()
    doc["impact"]["sites"].append(
        {"path": "tools/harness/gate.py", "role": "sibling", "in_scope": False, "reason": "phase 3 — recorded as LIM-001"}
    )
    findings = analysis.lint_analysis(doc)
    assert not any(f.code == "site_out_of_scope_without_reason" for f in findings)


def test_lint_light_tier_missing_strategy_and_adrs_is_fine():
    doc = _valid_full_analysis(tier="light")
    doc["strategy"] = None
    doc["impact"]["adrs"] = []
    findings = analysis.lint_analysis(doc)
    assert not any(f.code in ("full_missing_strategy", "full_missing_adrs") for f in findings)


def test_lint_full_tier_missing_strategy_is_a_finding():
    doc = _valid_full_analysis()
    doc["strategy"] = "   "
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "full_missing_strategy" for f in findings)


def test_lint_full_tier_empty_adrs_is_a_finding():
    doc = _valid_full_analysis()
    doc["impact"]["adrs"] = []
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "full_missing_adrs" for f in findings)


def test_lint_defect_kind_with_non_full_tier_is_a_finding():
    doc = _valid_full_analysis(tier="light", kind="defect")
    doc["why"]["reproduction"] = "tests/harness/test_x.py::test_repro"
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "defect_tier_not_full" for f in findings)


def test_lint_defect_kind_missing_reproduction_is_a_finding():
    doc = _valid_full_analysis(kind="defect")
    doc["why"]["reproduction"] = None
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "defect_missing_reproduction" for f in findings)


def test_lint_defect_kind_with_reproduction_and_full_tier_is_fine():
    doc = _valid_full_analysis(kind="defect")
    doc["why"]["reproduction"] = "tests/harness/test_x.py::test_repro"
    findings = analysis.lint_analysis(doc)
    assert not any(f.code in ("defect_tier_not_full", "defect_missing_reproduction") for f in findings)


def test_lint_hand_written_attestation_is_a_finding():
    doc = _valid_full_analysis()
    doc["reviewer_attestation"] = {
        "reviewer": "someone",
        "head_sha": "abc123",
        "agreed": True,
        "notes": "looks good",
    }
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "attestation.hand_written" for f in findings)


def test_lint_null_attestation_is_fine():
    doc = _valid_full_analysis()
    findings = analysis.lint_analysis(doc)
    assert not any(f.code == "attestation.hand_written" for f in findings)


def test_lint_cli_exits_1_with_findings(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004")
    doc = _valid_full_analysis()
    doc["class"] = ""
    _write_analysis(harness_dir, "TASK-0004", doc)

    rc = analysis.main(["lint", "TASK-0004", "--harness-dir", str(harness_dir)])
    assert rc == 1


# --------------------------------------------------------------------------
# sync
# --------------------------------------------------------------------------


def test_sync_writes_predicted_files_from_in_scope_sites(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    task_path = _write_task(harness_dir, "TASK-0004", predicted_files=[])
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = [
        {"path": "tools/harness/review.py", "role": "primary", "in_scope": True},
        {"path": "tools/harness/gate.py", "role": "sibling", "in_scope": True},
        {"path": "tools/harness/kickoff.py", "role": "sibling", "in_scope": False, "reason": "phase 3"},
    ]
    _write_analysis(harness_dir, "TASK-0004", doc)

    rc = analysis.main(["sync", "TASK-0004", "--harness-dir", str(harness_dir)])
    assert rc == 0

    updated = load_strict_file(task_path)
    assert updated["predicted_files"] == ["tools/harness/review.py", "tools/harness/gate.py"]


def test_sync_dry_run_does_not_write(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    task_path = _write_task(harness_dir, "TASK-0004", predicted_files=[])
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = [
        {"path": "tools/harness/review.py", "role": "primary", "in_scope": True},
    ]
    _write_analysis(harness_dir, "TASK-0004", doc)

    rc = analysis.main(["sync", "TASK-0004", "--dry-run", "--harness-dir", str(harness_dir)])
    assert rc == 0

    updated = load_strict_file(task_path)
    assert updated["predicted_files"] == []


def test_sync_preserves_comments_via_roundtrip_writer(tmp_path):
    harness_dir = _harness_dir(tmp_path)
    task_path = harness_dir / "tasks" / "TASK-0004.yaml"
    task_path.write_text(
        "# a load-bearing comment\n"
        "id: TASK-0004\n"
        "phase: 2\n"
        "title: a task\n"
        "status: proposed\n"
        "predicted_files: []\n"
    )
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = [
        {"path": "tools/harness/review.py", "role": "primary", "in_scope": True},
    ]
    _write_analysis(harness_dir, "TASK-0004", doc)

    rc = analysis.main(["sync", "TASK-0004", "--harness-dir", str(harness_dir)])
    assert rc == 0

    text = task_path.read_text()
    assert "# a load-bearing comment" in text


def test_sync_reports_diff_of_added_and_removed_paths(tmp_path, capsys):
    harness_dir = _harness_dir(tmp_path)
    _write_task(harness_dir, "TASK-0004", predicted_files=["tools/harness/old_stale.py"])
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = [
        {"path": "tools/harness/review.py", "role": "primary", "in_scope": True},
    ]
    _write_analysis(harness_dir, "TASK-0004", doc)

    rc = analysis.main(["sync", "TASK-0004", "--harness-dir", str(harness_dir)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "tools/harness/review.py" in out
    assert "tools/harness/old_stale.py" in out


# --- review round 2: impact.sites[].path type is never trusted -----------------


def test_in_scope_paths_always_returns_strings():
    """An unquoted `path: 123` parses as an int; every reader sorts / joins
    the result, so `in_scope_paths` coerces (keeps the site visible, so the
    downstream rules stay fail-closed) rather than crashing or dropping it."""
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = [
        {"path": 123, "role": "primary", "in_scope": True},
        {"path": "src/x.py", "role": "sibling", "in_scope": True},
    ]
    paths = analysis.in_scope_paths(doc)
    assert all(isinstance(p, str) for p in paths), paths
    assert sorted(paths) == ["123", "src/x.py"]


def test_lint_non_string_site_path_is_a_finding():
    doc = _valid_full_analysis()
    doc["impact"]["sites"].append({"path": 123, "role": "primary", "in_scope": True})
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "site_path_not_string" for f in findings), [str(f) for f in findings]


def test_lint_blank_site_path_is_a_finding():
    doc = _valid_full_analysis()
    doc["impact"]["sites"].append({"path": "  ", "role": "primary", "in_scope": True})
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "site_path_not_string" for f in findings), [str(f) for f in findings]


# --- review round 3: no reader trusts a container's SHAPE ------------------------


def _codes(findings) -> list[str]:
    return [f.code for f in findings]


def test_shape_findings_name_every_non_mapping_container_and_never_raise():
    """Review round 3: `impact: 5` / `reviewer_attestation: yes` / `why: x`
    raised AttributeError out of lint_analysis and in_scope_paths — and,
    since S3/S4/S5 run under run_all with no try/except, out of the whole
    check (fix 03's failure mode). ONE walker (`shape_findings`) names
    every shape defect; `lint_analysis` includes its findings."""
    doc = _valid_full_analysis()
    doc["why"] = "x"
    doc["impact"] = 5
    doc["reviewer_attestation"] = "yes"
    shape = analysis.shape_findings(doc)
    assert [f.code for f in shape] == ["field_not_mapping"] * 3, [str(f) for f in shape]
    assert [f.message.split(" ", 1)[0] for f in shape] == ["why", "impact", "reviewer_attestation"]
    lint = analysis.lint_analysis(doc)
    assert all(f in lint for f in shape), [str(f) for f in lint]


def test_shape_findings_cover_sites_list_and_site_entries_and_lists_inside_impact():
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = "src/x.py"
    doc["impact"]["adrs"] = "ADR-0001"
    doc["impact"]["contracts"] = 7
    messages = [f.message for f in analysis.shape_findings(doc)]
    assert [m.split(" ", 1)[0] for m in messages] == ["impact.sites", "impact.contracts", "impact.adrs"]
    assert all(f.code == "field_not_list" for f in analysis.shape_findings(doc))

    doc = _valid_full_analysis()
    doc["impact"]["sites"] = [1, {"path": "src/x.py", "role": "primary", "in_scope": True}]
    shape = analysis.shape_findings(doc)
    assert [(f.code, f.message.split(" ", 1)[0]) for f in shape] == [("field_not_mapping", "impact.sites[0]")]


def test_shape_findings_treat_null_as_absent_but_falsy_non_null_as_defects():
    for value in (0, "", [], False):
        doc = _valid_full_analysis()
        doc["impact"] = value
        assert _codes(analysis.shape_findings(doc)) == ["field_not_mapping"], value
    doc = _valid_full_analysis()
    doc["impact"] = None
    assert analysis.shape_findings(doc) == []


def test_shape_findings_and_lint_report_a_non_mapping_document():
    assert _codes(analysis.shape_findings(["a"])) == ["document_not_mapping"]
    assert _codes(analysis.shape_findings("a")) == ["document_not_mapping"]
    assert "document_not_mapping" in _codes(analysis.lint_analysis(["a"]))


def test_an_empty_document_is_a_finding_not_absent():
    """An empty / whitespace-only analysis file loads as None. At FIELD
    level null means absent (the skeleton writes nulls); at the ROOT it
    means a file that exists but holds nothing — a shape defect, or the
    task would be silently exempt from S4/S5."""
    shape = analysis.shape_findings(None)
    assert _codes(shape) == ["document_not_mapping"], [str(f) for f in shape]
    assert "empty" in shape[0].message
    assert "document_not_mapping" in _codes(analysis.lint_analysis(None))
    assert analysis.in_scope_paths(None) == []


def test_in_scope_paths_tolerates_every_non_mapping_shape():
    for impact in (5, "x", [1], 0, ""):
        doc = _valid_full_analysis()
        doc["impact"] = impact
        assert analysis.in_scope_paths(doc) == [], impact
    doc = _valid_full_analysis()
    doc["impact"]["sites"] = "src/x.py"
    assert analysis.in_scope_paths(doc) == []
    doc["impact"]["sites"] = [1, "src/y.py", {"path": "src/x.py", "role": "primary", "in_scope": True}]
    assert analysis.in_scope_paths(doc) == ["src/x.py"]
    assert analysis.in_scope_paths(["a"]) == []


def test_lint_tier_that_carries_no_file_is_a_finding():
    """`new` refuses exempt/cosmetic (no analysis file by design); lint
    used to accept such a file silently, so the two readers disagreed on
    what an `tier: exempt` analysis file means (review round 3 NB-6)."""
    for tier in analysis.NO_FILE_TIERS:
        doc = _valid_full_analysis()
        doc["tier"] = tier
        assert "tier_carries_no_file" in _codes(analysis.lint_analysis(doc)), tier


def test_lint_never_raises_when_nested_blocks_are_not_mappings():
    """The docstring promise — "never raises on a structurally short
    document" — must hold for the WRONG-shaped document too: `why`,
    `impact`, `reviewer_attestation` given as scalars or lists report as
    findings, not as AttributeError."""
    doc = _valid_full_analysis()
    doc["why"] = "just a string"
    doc["impact"] = [1]
    doc["reviewer_attestation"] = "y"
    findings = analysis.lint_analysis(doc)
    assert any(f.code == "empty_block" and "why.statement" in f.message for f in findings)
    assert any(f.code == "sites_empty" for f in findings)
    assert analysis.in_scope_paths(doc) == []
