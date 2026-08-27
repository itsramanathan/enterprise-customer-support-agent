"""Fix 03 §2 — the universal rule: no module under `tools/harness/` calls
`yaml.safe_load`/`yaml.load` directly except `_yaml.py` itself. Every
reader routes through the strict loader (`load_strict`/`load_strict_file`)
so a duplicate key is caught wherever it appears, not just in the files
whichever caller happened to remember to check.

AST-based (not grep): a comment or docstring mentioning `yaml.safe_load`
(several already do, describing the very defect this fix closes) must not
trip this.
"""
from __future__ import annotations

import ast
from pathlib import Path

TOOLS_HARNESS = Path(__file__).resolve().parents[2] / "tools" / "harness"


def _find_yaml_load_calls(tree: ast.Module) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in ("safe_load", "load")
            and isinstance(func.value, ast.Name)
            and func.value.id == "yaml"
        ):
            calls.append(node)
    return calls


def test_no_module_under_tools_harness_calls_yaml_safe_load_directly() -> None:
    violations: list[str] = []
    for path in sorted(TOOLS_HARNESS.glob("*.py")):
        if path.name == "_yaml.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        calls = _find_yaml_load_calls(tree)
        for call in calls:
            violations.append(f"{path.relative_to(TOOLS_HARNESS.parent.parent)}:{call.lineno}")

    assert not violations, (
        f"direct yaml.safe_load/yaml.load call(s) outside tools/harness/_yaml.py: {violations} — "
        "route through tools.harness._yaml.load_strict/load_strict_file instead"
    )


def test_yaml_py_itself_is_exempt_and_exists() -> None:
    """Sanity: the exemption must point at a real file, or the test above
    passes vacuously because nothing was ever excluded."""
    assert (TOOLS_HARNESS / "_yaml.py").exists(), "tools/harness/_yaml.py does not exist yet"
