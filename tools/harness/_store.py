"""YAML loading shared by kickoff.py and retrieve.py.

Both tools read the same three record kinds (task ledger entries,
experiences, invariants) from a `.harness` directory. Centralizing that here
keeps the file-naming convention (`TASK-*.yaml`, `EXP-*.yaml`, `INV-*.yaml`)
and the "one .yaml document per file" assumption in one place.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, TextIO

from tools.harness._yaml import dump_roundtrip, load_strict_file

# tools/harness/_store.py -> tools/harness -> tools -> repo root
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HARNESS_DIR = REPO_ROOT / ".harness"


def load_yaml(path: Path) -> dict[str, Any]:
    """Load one YAML document via the strict loader (fix 03,
    docs/harness-fixes/03-strict-yaml-loading.md) — raises
    `tools.harness._yaml.DuplicateKeyError` on a duplicate key at any
    depth, and `ValueError` if the file is missing or not a mapping."""
    data = load_strict_file(path)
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


def _atomic_write(path: Path, write_fn: Callable[[TextIO], None]) -> None:
    """Shared atomic-write core (fix 06 §2): write into a sibling temp file
    in the SAME directory (so the final `os.replace` is on the same
    filesystem — required for it to be atomic at all), fsync it, then
    replace the target in one atomic filesystem operation — `path` is
    either its OLD complete content or its NEW complete content, never a
    partial write. On any exception before the replace, the temp file is
    removed and the exception re-raised — the caller sees the same failure
    it would have without this wrapper, but the target is left exactly as
    it was. `write_fn` receives the open temp file handle and does the
    actual serialization; both `write_yaml_atomic` below (plain-dict
    writers) and `tools.harness._yaml.dump_roundtrip` (comment-preserving
    writers, fix 07) share this one mechanism rather than each
    reimplementing temp-file/fsync/replace.

    `_store.py` is the one module under tools/harness/ permitted to open a
    file in write mode (see tests/harness/test_atomic_writes.py's AST
    rule) — every writer, round-trip or not, routes through this
    function (directly, or via `write_yaml_atomic`/`dump_roundtrip`)."""
    tmp_path = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tmp_path.open("w", encoding="utf-8") as fh:
            write_fn(fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def write_yaml_atomic(path: Path, data: Any) -> None:
    """Write `data` as YAML to `path` atomically (fix 06,
    docs/harness-fixes/06-retrieve-cli.md §2).

    Fix 07: the actual serialization is now `tools.harness._yaml.
    dump_roundtrip` (ruamel's round-trip dumper) rather than
    `yaml.safe_dump` — every YAML write under tools/harness/ goes through
    one serializer (see tests/harness/test_no_direct_safe_load.py's
    extended AST rule: no `yaml.safe_dump` anywhere under tools/harness/,
    `_yaml.py` included — ruamel's dumper handles a plain `dict` exactly
    as well as PyYAML's did, so there was no need for a fallback). This
    function stays the name every caller with nothing to preserve already
    uses (a fresh record, or a fully-regenerated one like
    `evals/README.yaml`); a writer that must preserve existing comments
    calls `load_roundtrip`/`dump_roundtrip` directly instead — see
    docs/harness-fixes/07-record-preservation.md §2's ownership table."""
    dump_roundtrip(path, data)


def write_text_atomic(path: Path, text: str) -> None:
    """Fix 18-A: the plain-text sibling of `write_yaml_atomic`, for a
    writer whose payload isn't YAML (gate.py's preserved browser_qa
    stdout+stderr under `.harness/evidence/`) but still deserves the same
    crash safety a ledger write gets — a killed process or a full disk
    must never leave a half-written evidence file masquerading as
    complete. Routes through the same `_atomic_write` core as
    `write_yaml_atomic`/`dump_roundtrip`, so `_store.py` stays the one
    module under tools/harness/ that opens a file in write mode (see
    tests/harness/test_atomic_writes.py's AST rule)."""
    def _write(fh: TextIO) -> None:
        fh.write(text)

    _atomic_write(path, _write)
