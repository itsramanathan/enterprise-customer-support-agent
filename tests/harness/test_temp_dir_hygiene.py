"""R-K (batch integration, 2026-09-05): no test creates a temp directory outside
pytest's `tmp_path`.

The class: a bare `tempfile.mkdtemp()` / `TemporaryDirectory()` lands
wherever the process's TMPDIR points. Under the sandboxed shell this repo is
driven from, TMPDIR resolves to the checkout itself, so
`tests/harness/test_limits_ledger.py::_v1_repo_dir` dropped a throwaway git
repo into the repo root as `tmpXXXXXXXX/` on every run — 52 such
directories accumulated in the main checkout during one integration
session (4 had already been removed by hand on 2026-09-04/05). pytest's
`norecursedirs` keeps them out of collection, but they are untracked
clutter in the owner's working tree and, for a `TemporaryDirectory` used
as a subprocess cwd, a shadow tree inside the repo.

Two guards: the behavioural one runs the offending test module under a
scratch TMPDIR and asserts nothing lands there; the structural one refuses
any `tempfile` directory/file creation in tests/ that does not pass
`dir=` — every test already has `tmp_path` to hand.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_ROOT = REPO_ROOT / "tests"

_TEMPFILE_CREATORS = {"mkdtemp", "TemporaryDirectory", "mkstemp", "NamedTemporaryFile", "SpooledTemporaryFile", "TemporaryFile"}


def _tempfile_calls_without_dir(path: Path) -> list[str]:
    """`file:line: call` for every tempfile creator call in `path` that
    does not pass an explicit `dir=`."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "tempfile":
            imported_names.update(alias.asname or alias.name for alias in node.names)
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name: str | None = None
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "tempfile":
            name = func.attr
        elif isinstance(func, ast.Name) and func.id in imported_names:
            name = func.id
        if name in _TEMPFILE_CREATORS and not any(kw.arg == "dir" for kw in node.keywords):
            offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: tempfile.{name}(...) without dir=")
    return offenders


def test_no_test_creates_a_temp_dir_or_file_outside_tmp_path() -> None:
    offenders: list[str] = []
    for path in sorted(TESTS_ROOT.rglob("*.py")):
        if "node_modules" in path.parts:
            continue
        offenders.extend(_tempfile_calls_without_dir(path))
    assert offenders == [], "\n".join(
        ["tempfile creation without dir= (pass dir=tmp_path — TMPDIR may be the repo root):", *offenders]
    )


def test_running_the_leaking_module_under_a_scratch_tmpdir_creates_nothing_outside_tmp_path(tmp_path: Path) -> None:
    """Behavioural sibling: the module that leaked. Run it under a scratch
    TMPDIR (and an explicit pytest basetemp elsewhere) — whatever it
    creates must be under basetemp, never under TMPDIR."""
    scratch_tmpdir = tmp_path / "scratch-tmpdir"
    scratch_tmpdir.mkdir()
    basetemp = tmp_path / "basetemp"
    env = {**os.environ, "TMPDIR": str(scratch_tmpdir), "PYTHONPATH": "src"}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"--basetemp={basetemp}",
            "tests/harness/test_limits_ledger.py",
            "-k",
            "version_1_is_refused",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    leaked = sorted(p.name for p in scratch_tmpdir.iterdir())
    assert leaked == [], f"the test run created these under TMPDIR: {leaked}"
