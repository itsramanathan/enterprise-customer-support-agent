"""A ledger record that says one thing and is read as another.

`yaml.safe_load` silently keeps the LAST of two duplicate keys. A record can
therefore carry a block a human reads, plus a second block of the same name
that is what every tool actually sees — with no error anywhere. That is the
exact "the record disagrees with itself" class this harness exists to detect,
and check.py did not detect it.

Found live: `.harness/tasks/TASK-0005.yaml` was committed with TWO top-level
`reconciliation:` keys (lines 215 and 316). The hand-written one, carrying the
commentary explaining the reconciliation, was silently discarded; the tools
read the second. check.py exited 0 on that file.

The failure mode matters more than the instance. A duplicated `status:`,
`gates:` or `commits:` key would let a record display one state to a reader and
report another to every validator — which is indistinguishable from tampering
even when, as here, it was an editing mistake.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tools.harness import check as check_module


def duplicate_top_level_keys(path: Path) -> list[str]:
    """Resolved at call time rather than imported at module scope ON PURPOSE.

    A plain `from ... import duplicate_top_level_keys` is a COLLECTION error
    while the function does not exist yet, which takes this whole file down
    instead of failing its tests — and a red test must fail inside a test body,
    where the message says what is missing. (Learned twice in one session: an
    unresolvable import also makes `npx playwright test --list` report 0 tests
    for the entire suite.)
    """
    detector = getattr(check_module, "duplicate_top_level_keys", None)
    assert detector is not None, (
        "tools/harness/check.py defines no duplicate_top_level_keys, so nothing detects a "
        "ledger record that declares the same top-level key twice — yaml.safe_load keeps the "
        "last silently."
    )
    return detector(path)

REPO_ROOT = Path(__file__).resolve().parents[2]
LEDGER_DIRS = [
    REPO_ROOT / ".harness" / "tasks",
    REPO_ROOT / ".harness" / "learned" / "invariants",
    REPO_ROOT / ".harness" / "learned" / "experiences",
]


def _ledger_files() -> list[Path]:
    files: list[Path] = []
    for directory in LEDGER_DIRS:
        if directory.exists():
            files.extend(sorted(directory.glob("*.yaml")))
    return files


def test_discovery_finds_ledger_records() -> None:
    """Assert the enumeration is non-empty before concluding "no duplicates".
    A guard whose discovery returns nothing passes vacuously and is
    indistinguishable from a real pass in a summary."""
    files = _ledger_files()
    assert files, f"No ledger records discovered under {[str(d) for d in LEDGER_DIRS]}"
    assert len(files) >= 5, f"Only {len(files)} record(s) discovered; expected the full ledger."


def test_detector_reports_a_duplicate_key(tmp_path: Path) -> None:
    """The detector itself, on a record built to contain the defect."""
    record = tmp_path / "TASK-9999.yaml"
    record.write_text(
        "id: TASK-9999\nstatus: proposed\nreconciliation:\n  a: 1\nreconciliation:\n  b: 2\n",
        encoding="utf-8",
    )

    assert duplicate_top_level_keys(record) == ["reconciliation"]


def test_detector_is_quiet_on_a_clean_record(tmp_path: Path) -> None:
    """And does not cry wolf: a nested key repeating under different parents is
    not a duplicate, or every record would trip this."""
    record = tmp_path / "TASK-9998.yaml"
    record.write_text(
        "id: TASK-9998\ngates:\n  developer_loop:\n    status: pass\n"
        "  browser_qa:\n    status: pass\n",
        encoding="utf-8",
    )

    assert duplicate_top_level_keys(record) == []


@pytest.mark.parametrize("record", _ledger_files(), ids=lambda p: p.name)
def test_no_ledger_record_has_duplicate_top_level_keys(record: Path) -> None:
    """The real repository, one test per record so the failure names the file."""
    duplicates = duplicate_top_level_keys(record)
    assert not duplicates, (
        f"{record.relative_to(REPO_ROOT)} declares {duplicates} more than once at the top level. "
        "yaml.safe_load keeps only the last, so what a reader sees and what every tool reads "
        "are different documents."
    )


def test_a_duplicate_key_would_not_be_caught_by_plain_yaml_loading(tmp_path: Path) -> None:
    """Why a dedicated detector is needed at all: the standard loader accepts
    the broken document without complaint. If it raised, check.py's existing
    schema pass would already have caught this."""
    record = tmp_path / "dupe.yaml"
    record.write_text("a: 1\na: 2\n", encoding="utf-8")

    loaded = yaml.safe_load(record.read_text(encoding="utf-8"))

    assert loaded == {"a": 2}, "yaml.safe_load silently kept the last duplicate, as expected"
