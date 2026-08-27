"""Fix 09, "small checks bundled with this fix" — a ledger record's `id:`
must equal its filename stem, for tasks, invariants, and experiences.

Confirmed missing during fix 06b, which made the FILENAME (not the `id:`
field) the source of truth for task lookup — `retrieve.py reconcile
TASK-NNNN`, `gate.py`, and `review.py` all resolve a task by
`tasks_dir / f"{task_id}.yaml"`, never by reading `id:` back out and
comparing. A record whose `id:` silently disagrees with its own filename is
therefore invisible drift: every tool that loads it by path treats it as
the filename says, while a human reading the record's own `id:` field sees
something else.
"""
from __future__ import annotations

from pathlib import Path

from tools.harness import check as check_module


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_matching_id_raises_nothing(tmp_path: Path) -> None:
    harness = tmp_path / ".harness"
    _write(harness / "tasks" / "TASK-0001.yaml", "id: TASK-0001\nstatus: proposed\n")

    findings = check_module.check_record_id_mismatch(harness)

    assert not findings


def test_mismatched_task_id_is_blocking(tmp_path: Path) -> None:
    harness = tmp_path / ".harness"
    _write(harness / "tasks" / "TASK-0001.yaml", "id: TASK-0002\nstatus: proposed\n")

    findings = check_module.check_record_id_mismatch(harness)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.check_id == "record.id_mismatch"
    assert finding.blocking
    assert finding.record == "TASK-0001"
    assert "TASK-0002" in finding.message


def test_mismatched_invariant_id_is_blocking(tmp_path: Path) -> None:
    harness = tmp_path / ".harness"
    _write(harness / "learned" / "invariants" / "INV-SEC-0001.yaml", "id: INV-SEC-0002\nstate: ACTIVE\n")

    findings = check_module.check_record_id_mismatch(harness)

    assert len(findings) == 1
    assert findings[0].check_id == "record.id_mismatch"
    assert findings[0].record == "INV-SEC-0001"


def test_mismatched_experience_id_is_blocking(tmp_path: Path) -> None:
    harness = tmp_path / ".harness"
    _write(harness / "learned" / "experiences" / "EXP-0001.yaml", "id: EXP-0002\n")

    findings = check_module.check_record_id_mismatch(harness)

    assert len(findings) == 1
    assert findings[0].check_id == "record.id_mismatch"
    assert findings[0].record == "EXP-0001"


def test_task_risk_yaml_siblings_are_not_scanned(tmp_path: Path) -> None:
    """TASK-NNNN.risk.yaml is a different record (RISK-SCHEMA.yaml's
    shape, no top-level id: field expected to equal the task's stem) —
    the tasks glob must not sweep it in."""
    harness = tmp_path / ".harness"
    _write(harness / "tasks" / "TASK-0001.yaml", "id: TASK-0001\n")
    _write(harness / "tasks" / "TASK-0001.risk.yaml", "task_id: TASK-0001\nsurfaces: []\n")

    findings = check_module.check_record_id_mismatch(harness)

    assert not findings


def test_schema_files_are_not_scanned(tmp_path: Path) -> None:
    harness = tmp_path / ".harness"
    _write(harness / "tasks" / "SCHEMA.yaml", "not_an_id_field: true\n")
    _write(harness / "tasks" / "RISK-SCHEMA.yaml", "not_an_id_field: true\n")

    findings = check_module.check_record_id_mismatch(harness)

    assert not findings


def test_multiple_mismatches_all_reported(tmp_path: Path) -> None:
    harness = tmp_path / ".harness"
    _write(harness / "tasks" / "TASK-0001.yaml", "id: TASK-9999\n")
    _write(harness / "learned" / "invariants" / "INV-A-0001.yaml", "id: INV-A-0002\n")

    findings = check_module.check_record_id_mismatch(harness)

    assert {f.record for f in findings} == {"TASK-0001", "INV-A-0001"}


def test_real_ledger_has_no_id_mismatches() -> None:
    from tools.harness._store import DEFAULT_HARNESS_DIR

    findings = check_module.check_record_id_mismatch(DEFAULT_HARNESS_DIR)
    assert not findings, findings
