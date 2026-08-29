"""The control plane observes; it never writes to `.harness/` (design.md §0, §1).

Two independent enforcements, because either alone is escapable:

1. A static rule over the source — `write=True` and every harness writer name
   are forbidden anywhere under `tools/controlplane/`. This catches the change
   before it runs.
2. An observed rule — take a real snapshot of THIS repository and assert every
   mtime under `.harness/` is byte-identical afterwards. This catches a write
   that reached the filesystem by a route the grep did not anticipate.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

from tools.controlplane import snapshot

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE = REPO_ROOT / "tools" / "controlplane"

# Every writer under tools/harness/. `_store._atomic_write` is the single
# module-level primitive all of them route through, so naming it closes the
# "import the primitive directly" route as well.
FORBIDDEN_NAMES = (
    "write_yaml_atomic",
    "write_text_atomic",
    "dump_roundtrip",
    "_atomic_write",
    "_stamp_invariant",
    "emit_evals_readme",
)


def _sources() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def test_the_package_has_sources_to_check() -> None:
    # A vacuous static rule is worse than none: it reports PASS forever.
    assert len(_sources()) >= 6


def test_write_true_appears_nowhere_in_the_control_plane() -> None:
    offenders = []
    for path in _sources():
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if "write=True" in stripped.replace(" ", ""):
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{number}: {stripped}")
    assert not offenders, "run_all(write=True) mutates the ledger:\n" + "\n".join(offenders)


def _identifiers(tree: ast.AST) -> set[str]:
    """Every name this module actually imports, calls, or attributes.

    Deliberately AST-based rather than a text grep: these modules DOCUMENT
    which writers they must never touch, and a text rule would be tripped by
    the documentation that exists to prevent the very thing it checks for.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def test_no_harness_writer_is_imported_or_called() -> None:
    offenders = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        used = _identifiers(tree)
        for name in FORBIDDEN_NAMES:
            if name in used:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: uses {name}")
    assert not offenders, "forbidden harness writer referenced:\n" + "\n".join(offenders)


def test_only_reader_symbols_are_imported_from_tools_harness() -> None:
    """Whatever the control plane pulls out of `tools.harness` must be a reader.

    An allowlist rather than a denylist: a writer added to the harness
    tomorrow, under a name FORBIDDEN_NAMES has never heard of, still fails
    this the moment the control plane imports it.
    """
    allowed = {
        "load_yaml",
        "load_tasks",
        "load_invariants",
        "load_experiences",
        "GATE_PROVENANCE_FIELDS",
        "REQUIRED_GATES",
        "recorded_head_is_fresh_detailed",
        "recorded_head_is_fresh",
        "_diff_sha256_matches",
        "gate_is_valid_pass",
        "load_attestation_allowlist",
        "FreshnessResult",
        "AttestationAllowlist",
        "Finding",
        "run_all",
        "check",
    }
    offenders = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if not node.module.startswith("tools.harness"):
                continue
            for alias in node.names:
                if alias.name not in allowed:
                    offenders.append(
                        f"{path.relative_to(REPO_ROOT)}:{node.lineno}: "
                        f"imports {alias.name} from {node.module}"
                    )
    assert not offenders, "non-allowlisted harness symbol imported:\n" + "\n".join(offenders)


def test_no_module_opens_a_file_for_writing() -> None:
    """AST rule: no `open(..., 'w'|'a'|'x')` and no `Path.write_*` call."""
    offenders = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in (
                "write_text",
                "write_bytes",
                "mkdir",
                "unlink",
                "rename",
                "replace",
                "touch",
            ):
                # `dataclasses.replace` is a pure copy, not a filesystem op.
                if func.attr == "replace" and isinstance(func.value, ast.Name):
                    continue
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: .{func.attr}(")
            if isinstance(func, ast.Name) and func.id == "open":
                mode = ""
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    mode = str(node.args[1].value)
                for keyword in node.keywords:
                    if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
                        mode = str(keyword.value.value)
                if any(flag in mode for flag in ("w", "a", "x", "+")):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: open(mode={mode!r})")
    assert not offenders, "the control plane opened a file for writing:\n" + "\n".join(offenders)


def _mtimes(root: Path) -> dict[str, int]:
    stamps: dict[str, int] = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            full = os.path.join(dirpath, name)
            try:
                stamps[full] = os.stat(full).st_mtime_ns
            except OSError:
                continue
    return stamps


def test_a_real_snapshot_of_this_repo_changes_no_harness_mtime() -> None:
    harness = REPO_ROOT / ".harness"
    before = _mtimes(harness)
    assert before, ".harness/ must contain files for this test to mean anything"

    snapshot.build_snapshot(repo_root=REPO_ROOT)

    after = _mtimes(harness)
    assert set(before) == set(after), (
        "files appeared or vanished under .harness/: "
        f"{set(before).symmetric_difference(after)}"
    )
    changed = {path for path in before if before[path] != after[path]}
    assert not changed, f"the snapshot modified .harness/ files: {sorted(changed)}"
