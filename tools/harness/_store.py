"""YAML loading shared by kickoff.py and retrieve.py.

Both tools read the same three record kinds (task ledger entries,
experiences, invariants) from a `.harness` directory. Centralizing that here
keeps the file-naming convention (`TASK-*.yaml`, `EXP-*.yaml`, `INV-*.yaml`)
and the "one .yaml document per file" assumption in one place.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

# tools/harness/_store.py -> tools/harness -> tools -> repo root
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HARNESS_DIR = REPO_ROOT / ".harness"


def load_yaml(path: Path) -> dict[str, Any]:
    """Load one YAML document. Raises if the file is missing or not a mapping."""
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path} did not parse to a YAML mapping")
    return data


def load_records(dir_path: Path, prefix: str) -> list[dict[str, Any]]:
    """Load every `<prefix>*.yaml` file in `dir_path` as one record each.

    Returns an empty list if the directory doesn't exist yet (the concurrent
    memory-seeder / task-ledger agents may not have created it), sorted by
    filename so results are deterministic.
    """
    if not dir_path.is_dir():
        return []
    records = []
    for path in sorted(dir_path.glob(f"{prefix}*.yaml")):
        records.append(load_yaml(path))
    return records


def load_tasks(harness_dir: Path) -> list[dict[str, Any]]:
    return load_records(harness_dir / "tasks", "TASK-")


def load_experiences(harness_dir: Path) -> list[dict[str, Any]]:
    return load_records(harness_dir / "learned" / "experiences", "EXP-")


def load_invariants(harness_dir: Path) -> list[dict[str, Any]]:
    return load_records(harness_dir / "learned" / "invariants", "INV-")
