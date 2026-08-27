"""R1: gate.py's local developer_loop must run the SAME backend commands as
.github/workflows/python-ci.yml — not a narrower subset. Two independently
hand-maintained command lists drifted before (gate.py stayed on bare
`pytest -q` / `mypy src` after CI moved to `python3 -m pytest -q` /
`python3 -m mypy src tools/harness tests`, in 374a2f5), which let a
developer see local green on something CI would reject. This test parses
the workflow file's actual `run:` steps and asserts they match
gate.BACKEND_DEV_LOOP_COMMANDS, so the two can't silently re-diverge — a
change to either side without the other fails this test, in CI as well as
locally.

Comparison is over the TOOL-AND-ARGS portion only (everything after
element 0), not the full command. The interpreters are expected to
differ: gate.py binds directly to `sys.executable` (HAR-005 — a workflow
file cannot reference the interpreter that will actually run it, so CI
necessarily still names the literal `python3`). That difference is
correct, not drift; comparing it would make this test fail on the fix it
exists to protect.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import gate

WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "python-ci.yml"


def _step_run_commands(step_name: str) -> list[str]:
    """Return the shell commands actually run by the named step in
    python-ci.yml's test-and-typecheck job. Splits a multi-line `run:`
    block on `|`/`&&` boundaries isn't needed here — every step this test
    cares about is a single command line, possibly followed by a pipe into
    `tee` (stripped)."""
    workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["test-and-typecheck"]["steps"]
    for step in steps:
        if step.get("name") == step_name:
            run = step["run"]
            # Strip a trailing `2>&1 | tee ...` (the "Run tests" step
            # redirects stderr and pipes output to a log file for the next
            # step to grep) — neither is part of the command itself.
            command_part = run.split("2>&1")[0].split("|")[0].strip()
            return command_part.split()
    raise AssertionError(f"no step named {step_name!r} found in {WORKFLOW_PATH}")


def _tool_and_args(cmd: list[str]) -> list[str]:
    """Drop the leading interpreter token — the part that legitimately
    differs between CI's literal `python3` and gate.py's `sys.executable`."""
    return cmd[1:]


def test_ci_pytest_command_matches_gate_py():
    """structural-only: this compares two STATIC ARTIFACTS (a Python list
    constant, `gate.BACKEND_DEV_LOOP_COMMANDS`, against the CI workflow
    YAML's parsed `run:` steps) — neither command is ever executed here.
    There is no runtime behaviour to pair with: the guarantee itself IS
    that the two configs agree in source, which is what a config-parity
    check inherently proves. (fix 12b, docs/harness-fixes/12-behaviour-
    tests.md's follow-up)"""
    ci_command = _step_run_commands("Run tests")
    assert ci_command[0] in ("python3", "python")
    assert _tool_and_args(ci_command) == ["-m", "pytest", "-q"]

    matching = [cmd for cmd in gate.BACKEND_DEV_LOOP_COMMANDS if _tool_and_args(cmd) == ["-m", "pytest", "-q"]]
    assert matching, (
        f"CI runs 'pytest -q' but no command in gate.BACKEND_DEV_LOOP_COMMANDS matches it "
        f"(tool-and-args only): {gate.BACKEND_DEV_LOOP_COMMANDS!r}"
    )
    assert matching[0][0] == sys.executable, "gate.py's pytest command must bind to sys.executable (HAR-005)"


def test_ci_mypy_command_matches_gate_py():
    """structural-only: same reason as test_ci_pytest_command_matches_gate_py
    above — a config-parity check between two static artifacts, neither
    executed."""
    ci_command = _step_run_commands("Run type check")

    matching = [
        cmd for cmd in gate.BACKEND_DEV_LOOP_COMMANDS if _tool_and_args(cmd) == _tool_and_args(ci_command)
    ]
    assert matching, (
        f"CI runs {ci_command!r} but no command in gate.BACKEND_DEV_LOOP_COMMANDS matches its "
        f"tool-and-args {_tool_and_args(ci_command)!r} — the local developer_loop gate no "
        "longer type-checks the same scope CI does."
    )
    assert matching[0][0] == sys.executable, "gate.py's mypy command must bind to sys.executable (HAR-005)"


def test_gate_py_does_not_check_a_narrower_scope_than_ci():
    """Belt-and-suspenders on the exact regression: CI's mypy scope must be
    a subset of (here, equal to) what gate.py runs, so a developer can never
    see local green on something CI's wider scope would reject.

    structural-only: same reason as the two tests above — a set-containment
    check between two static command-string configs, neither executed."""
    ci_mypy = set(_tool_and_args(_step_run_commands("Run type check")))
    gate_mypy_commands = [cmd for cmd in gate.BACKEND_DEV_LOOP_COMMANDS if "mypy" in cmd]
    assert gate_mypy_commands, "gate.py's BACKEND_DEV_LOOP_COMMANDS has no mypy invocation at all"
    gate_mypy = set(_tool_and_args(gate_mypy_commands[0]))
    assert ci_mypy <= gate_mypy, (
        f"CI's mypy command {ci_mypy} checks paths gate.py's {gate_mypy} does not — "
        "gate.py must check at least everything CI checks."
    )
