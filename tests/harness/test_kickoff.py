"""Offline tests for tools/harness/kickoff.py against fixture YAML in tmp_path.

Never touches the real .harness/ store, so these don't break when the real
memories change.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tools.harness import kickoff

PRODUCT_BUILD_MEMORY = """\
## 6. Phase plan

### Phase 0 — Product shell

**Goal:** make the product visible.

**Definition of done:** dashboard loads.

### Phase 1 — Workspace and agents

**Goal:** create the tenant boundary.

**Definition of done:** cross-workspace access fails closed.
"""


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _make_harness(tmp_path: Path, *, open_decisions=None) -> Path:
    harness_dir = tmp_path / ".harness"
    (harness_dir / "product_build_memory.md").parent.mkdir(parents=True, exist_ok=True)
    (harness_dir / "product_build_memory.md").write_text(PRODUCT_BUILD_MEMORY, encoding="utf-8")

    _write_yaml(
        harness_dir / "kickoff.yaml",
        {
            "project": "test-project",
            "phases": [
                {"id": 0, "name": "Product shell", "status": "complete"},
                {"id": 1, "name": "Workspace and agents", "status": "next"},
            ],
            "open_decisions": open_decisions if open_decisions is not None else [],
        },
    )

    _write_yaml(
        harness_dir / "tasks" / "TASK-0002.yaml",
        {"id": "TASK-0002", "phase": 1, "title": "Workspace slice", "status": "proposed"},
    )

    return harness_dir


def test_kickoff_reports_the_right_next_phase(tmp_path: Path) -> None:
    harness_dir = _make_harness(tmp_path)
    report = kickoff.build_report(harness_dir)

    assert "Current phase: 0 — Product shell (complete)" in report
    assert "Next phase: 1 — Workspace and agents" in report
    assert "Goal: create the tenant boundary." in report
    assert "Definition of done: cross-workspace access fails closed." in report
    assert "TASK-0002: Workspace slice" in report


def test_kickoff_flags_open_decision_blocking_next_phase(tmp_path: Path) -> None:
    harness_dir = _make_harness(
        tmp_path,
        open_decisions=[
            {"id": "DEC-01", "question": "Pick an auth provider.", "blocks": [1], "status": "open"}
        ],
    )
    report = kickoff.build_report(harness_dir)

    assert "BLOCKED" in report
    assert "DEC-01: Pick an auth provider." in report


def test_kickoff_exits_nonzero_on_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_harness = tmp_path / "nope"
    monkeypatch.setattr("sys.argv", ["kickoff", "--harness-dir", str(empty_harness)])

    exit_code = kickoff.main()

    assert exit_code != 0


def test_kickoff_flags_pending_proof_invariant(tmp_path: Path) -> None:
    harness_dir = _make_harness(tmp_path)
    _write_yaml(
        harness_dir / "learned" / "invariants" / "INV-TEST-0001.yaml",
        {
            "id": "INV-TEST-0001",
            "statement": "Sessions must be signed.",
            "severity": "critical",
            "derived_from": [],
            "proof_status": "pending",
            "state": "ACTIVE",
        },
    )

    report = kickoff.build_report(harness_dir)

    assert "INV-TEST-0001" in report
    assert "UNENFORCED — proof_status: pending" in report
