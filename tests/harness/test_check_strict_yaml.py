"""Fix 03 §3 — `check_strict_yaml` (replacing `check_duplicate_ledger_keys`)
walks EVERY `*.yaml` under `.harness/` recursively, not just
`tasks/`, `learned/invariants/`, `learned/experiences/` — a duplicate key
in `kickoff.yaml`, `learned/evals/README.yaml`, a `*.risk.yaml`, or
`sanctioned-exceptions.yaml` was previously invisible.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from tools.harness import check


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _write_raw(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_duplicate_key_in_kickoff_yaml_is_a_blocking_finding(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_raw(
        harness_dir / "kickoff.yaml",
        "project: fixture\nphases:\n  - id: 0\n    name: Phase 0\n    name: Phase Zero\n",
    )

    findings = check.check_strict_yaml(harness_dir)

    matches = [f for f in findings if f.check_id == "record.duplicate_key" and "kickoff.yaml" in f.record]
    assert len(matches) == 1, findings
    assert "name" in matches[0].message


def test_duplicate_key_in_evals_readme_is_a_blocking_finding(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_raw(
        harness_dir / "learned" / "evals" / "README.yaml",
        "evals:\n  - invariant: INV-X-0001\n    status: passing\n    status: broken\n",
    )

    findings = check.check_strict_yaml(harness_dir)

    matches = [
        f for f in findings if f.check_id == "record.duplicate_key" and "evals/README.yaml" in f.record
    ]
    assert len(matches) == 1, findings


def test_duplicate_key_in_a_risk_yaml_is_a_blocking_finding(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_raw(
        harness_dir / "tasks" / "TASK-0001.risk.yaml",
        "task: TASK-0001\nsurfaces:\n  - kind: atomicity\n    kind: concurrency\n",
    )

    findings = check.check_strict_yaml(harness_dir)

    matches = [
        f for f in findings if f.check_id == "record.duplicate_key" and "TASK-0001.risk.yaml" in f.record
    ]
    assert len(matches) == 1, findings


def test_duplicate_key_in_sanctioned_exceptions_is_a_blocking_finding(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_raw(
        harness_dir / "sanctioned-exceptions.yaml",
        "exceptions:\n  - check_id: x\n    record: y\n    owner: a\n    owner: b\n",
    )

    findings = check.check_strict_yaml(harness_dir)

    matches = [
        f
        for f in findings
        if f.check_id == "record.duplicate_key" and "sanctioned-exceptions.yaml" in f.record
    ]
    assert len(matches) == 1, findings


def test_run_all_reports_an_unrelated_finding_from_a_different_loadable_file(tmp_path: Path) -> None:
    """One corrupt file must not hide a genuine finding from another,
    perfectly loadable file (fix 03 §6: run_all must not abort on the
    first bad file)."""
    from tests.invariants._discovery import CANONICAL_CATEGORIES

    harness_dir = tmp_path / ".harness"

    schema = {
        "vocabularies": {
            "status": ["proposed", "gated", "verified", "complete"],
            "gate_status": ["pending", "pass", "fail", "skipped"],
        }
    }
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", schema)

    # An unrelated, perfectly loadable task with a status OUTSIDE the
    # vocabulary — a genuine schema_conformance finding, nothing to do
    # with strict-YAML loading.
    _write_yaml(
        harness_dir / "tasks" / "TASK-0001.yaml",
        {"id": "TASK-0001", "phase": 0, "status": "done", "gates": {}},
    )

    # A different, corrupt file — must be reported AS WELL, not instead of.
    _write_raw(harness_dir / "kickoff.yaml", "project: fixture\nphases:\n  - id: 0\n    id: 1\n")

    _write_yaml(
        harness_dir / "learned" / "repo-model" / "index.yaml",
        {"discovery_categories": {category: {"present": False} for category in CANONICAL_CATEGORIES}},
    )
    _write_raw(harness_dir / "attestation-paths.yaml", "version: 1\npatterns: []\n")

    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=(("CLAUDE.md", "X.md"),))

    kickoff_findings = [f for f in findings if f.check_id == "record.duplicate_key" and "kickoff.yaml" in f.record]
    schema_findings = [f for f in findings if f.check_id == "schema.status"]

    assert kickoff_findings, f"missing kickoff.yaml duplicate finding: {findings}"
    assert schema_findings, f"missing unrelated schema finding from a different, loadable file: {findings}"
