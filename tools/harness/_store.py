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


def load_records(
    dir_path: Path, prefix: str, *, glob_pattern: str | None = None
) -> list[dict[str, Any]]:
    """Load every file matching `glob_pattern` (default `<prefix>*.yaml`) in
    `dir_path` as one record each.

    Returns an empty list if the directory doesn't exist yet (the concurrent
    memory-seeder / task-ledger agents may not have created it), sorted by
    filename so results are deterministic.
    """
    if not dir_path.is_dir():
        return []
    pattern = glob_pattern or f"{prefix}*.yaml"
    records = []
    for path in sorted(dir_path.glob(pattern)):
        records.append(load_yaml(path))
    return records


def load_tasks(harness_dir: Path) -> list[dict[str, Any]]:
    """TASK-NNNN.yaml only — deliberately NOT `TASK-*.yaml`.

    M5 (RISK-SCHEMA.yaml) added `TASK-NNNN.risk.yaml` sidecars into this
    same directory: a different record shape entirely (no `id`/`gates`,
    just `task`/`surfaces`/...). A naive `TASK-*.yaml` glob matches both,
    so every caller of this function used to need its own defensive filter
    to avoid misreading a risk sidecar as a task with a null status —
    check.py grew one first (`_load_task_records`, now retired) after it
    surfaced a phantom `status=None` finding; kickoff.py and retrieve.py
    would have hit the same thing had they ranged over `status`/`id`
    differently. Three callers independently guarding against the same
    malformed input is itself a seam waiting to drift, so the fix belongs
    here: the glob is anchored to exactly 4 digits before a literal
    `.yaml` suffix, which structurally excludes `TASK-0003.risk.yaml` (its
    extra `.risk` segment doesn't match `[0-9][0-9][0-9][0-9].yaml`) with
    no caller-side filtering required.
    """
    return load_records(
        harness_dir / "tasks", "TASK-", glob_pattern="TASK-[0-9][0-9][0-9][0-9].yaml"
    )


def load_experiences(harness_dir: Path) -> list[dict[str, Any]]:
    return load_records(harness_dir / "learned" / "experiences", "EXP-")


def load_invariants(harness_dir: Path) -> list[dict[str, Any]]:
    return load_records(harness_dir / "learned" / "invariants", "INV-")
