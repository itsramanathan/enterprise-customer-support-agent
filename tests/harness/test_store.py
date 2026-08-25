"""Tests for tools/harness/_store.py's shared YAML loading.

Mirrors test_kickoff.py/test_check.py's approach: a self-contained fixture
`.harness` tree in tmp_path, never the real store.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from tools.harness import _store


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_load_tasks_does_not_load_a_risk_yaml_sidecar_as_a_task(tmp_path: Path) -> None:
    """The property, not the glob: M5's `TASK-NNNN.risk.yaml` sidecars live
    in the same directory as real task ledger files (RISK-SCHEMA.yaml) with
    a completely different shape — no `id`/`gates`, just `task`/`surfaces`.
    A naive `TASK-*.yaml` glob (the bug this test encodes, and the one
    check.py had to guard against defensively before this fix) matches
    both. load_tasks() must return only real task records."""
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "tasks" / "TASK-0003.risk.yaml", {"task": "TASK-0003", "surfaces": []})
    _write_yaml(
        harness_dir / "tasks" / "TASK-0004.yaml",
        {"id": "TASK-0004", "phase": 1, "status": "proposed", "gates": {}},
    )

    records = _store.load_tasks(harness_dir)

    assert [r["id"] for r in records] == ["TASK-0004"]


def test_load_tasks_loads_multiple_real_tasks(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "tasks" / "TASK-0001.yaml", {"id": "TASK-0001", "phase": 0})
    _write_yaml(harness_dir / "tasks" / "TASK-0002.yaml", {"id": "TASK-0002", "phase": 1})

    records = _store.load_tasks(harness_dir)

    assert sorted(r["id"] for r in records) == ["TASK-0001", "TASK-0002"]


def test_load_tasks_ignores_non_task_yaml_in_the_tasks_dir(tmp_path: Path) -> None:
    """SCHEMA.yaml and RISK-SCHEMA.yaml also live in .harness/tasks/ and
    must never be mistaken for a task record."""
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", {"vocabularies": {"status": []}})
    _write_yaml(harness_dir / "tasks" / "RISK-SCHEMA.yaml", {"evidence": []})
    _write_yaml(harness_dir / "tasks" / "TASK-0001.yaml", {"id": "TASK-0001", "phase": 0})

    records = _store.load_tasks(harness_dir)

    assert [r["id"] for r in records] == ["TASK-0001"]


def test_load_tasks_returns_empty_list_when_tasks_dir_missing(tmp_path: Path) -> None:
    assert _store.load_tasks(tmp_path / ".harness") == []


def test_load_tasks_rejects_a_five_digit_task_id(tmp_path: Path) -> None:
    """The glob is anchored to exactly 4 digits (TASK-NNNN) — this isn't
    a real naming convention in use, but pins the pattern's exactness
    rather than leaving `[0-9]{4,}` ambiguity untested."""
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "tasks" / "TASK-00001.yaml", {"id": "TASK-00001"})
    assert _store.load_tasks(harness_dir) == []


def test_load_records_default_pattern_still_works_for_invariants_and_experiences(
    tmp_path: Path,
) -> None:
    """load_records()'s new glob_pattern parameter is optional — every
    other caller (load_invariants, load_experiences) keeps working
    unmodified with the default `<prefix>*.yaml` behavior."""
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "learned" / "invariants" / "INV-0001.yaml", {"id": "INV-0001"})
    _write_yaml(harness_dir / "learned" / "experiences" / "EXP-0001.yaml", {"id": "EXP-0001"})

    assert [r["id"] for r in _store.load_invariants(harness_dir)] == ["INV-0001"]
    assert [r["id"] for r in _store.load_experiences(harness_dir)] == ["EXP-0001"]
