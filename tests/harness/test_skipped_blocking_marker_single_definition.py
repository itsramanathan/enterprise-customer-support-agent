"""Fix 05b §2 — one definition of the SKIPPED-BLOCKING marker.

Fix 05 introduced `tools/harness/_proof_runner.py`'s
`SKIPPED_BLOCKING_MARKER = "SKIPPED-BLOCKING"` without removing the
pre-existing, identical constant in `tools/harness/gate.py` — two modules
independently declaring "this is the string that means an infra claim went
unproven", which can silently drift out of sync if one is ever edited
without the other (the whole point of the marker is that gate.py and the
proof runner must agree on it byte-for-byte). This test enforces there is
exactly one assignment of that literal under `tools/harness/`; gate.py must
import the name from `_proof_runner`, not redeclare it.

AST-based (not grep): a comment/docstring mentioning "SKIPPED-BLOCKING"
(several already do, describing the very marker this test is about) must
not trip this — only an actual assignment of the string literal counts.
"""
from __future__ import annotations

import ast
from pathlib import Path

TOOLS_HARNESS = Path(__file__).resolve().parents[2] / "tools" / "harness"
MARKER_VALUE = "SKIPPED-BLOCKING"


def _find_marker_assignments(tree: ast.Module) -> list[ast.Assign]:
    """Every `NAME = "SKIPPED-BLOCKING"` module-level (or nested) assignment
    — restricted to `ast.Assign` nodes whose value is exactly this string
    constant, so an f-string or a comparison (`marker in output`) that
    merely mentions the text is never counted."""
    found: list[ast.Assign] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        value = node.value
        if isinstance(value, ast.Constant) and value.value == MARKER_VALUE:
            found.append(node)
    return found


def test_skipped_blocking_marker_is_assigned_exactly_once_under_tools_harness() -> None:
    """structural-only: "a constant is assigned exactly once across a
    package" is a property of source text — no runtime call can distinguish
    one definition from an accidental second one; only counting the
    assignments proves it. (fix 12b)"""
    assignments: list[str] = []
    for path in sorted(TOOLS_HARNESS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in _find_marker_assignments(tree):
            assignments.append(f"{path.relative_to(TOOLS_HARNESS.parent.parent)}:{node.lineno}")

    assert len(assignments) == 1, (
        f"expected exactly one `SKIPPED_BLOCKING_MARKER = {MARKER_VALUE!r}`-shaped assignment "
        f"under tools/harness/, found {len(assignments)}: {assignments} — every other module "
        "must `from tools.harness._proof_runner import SKIPPED_BLOCKING_MARKER`, not redeclare it"
    )


def test_the_one_definition_lives_in_proof_runner() -> None:
    """Anchor WHERE the single definition must live, not just that there is
    one — _proof_runner.py is the shared module every consumer (risk.py
    verify, check.py proof liveness, gate.py developer_loop) already routes
    through post-fix-05, so it is the natural single source.

    structural-only: same reason as
    test_skipped_blocking_marker_is_assigned_exactly_once_under_tools_harness
    above."""
    tree = ast.parse((TOOLS_HARNESS / "_proof_runner.py").read_text(encoding="utf-8"))
    assert _find_marker_assignments(tree), (
        "tools/harness/_proof_runner.py does not define SKIPPED_BLOCKING_MARKER"
    )


def test_gate_py_imports_the_marker_rather_than_redeclaring_it() -> None:
    """structural-only: an AST import-presence check — same reasoning as
    the two tests above."""
    tree = ast.parse((TOOLS_HARNESS / "gate.py").read_text(encoding="utf-8"))
    imports_it = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "tools.harness._proof_runner"
        and any(alias.name == "SKIPPED_BLOCKING_MARKER" for alias in node.names)
        for node in ast.walk(tree)
    )
    assert imports_it, "gate.py must `from tools.harness._proof_runner import SKIPPED_BLOCKING_MARKER`"
