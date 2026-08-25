"""HAR-005, gate.py's side: `BACKEND_DEV_LOOP_COMMANDS` records
`["python3", "-m", "pytest", "-q"]`. `python3` is PATH-resolved — a policy,
not an interpreter — the same exposure check.py already had and fixed via
tools/harness/_hermetic_exec.bind_to_interpreter. This tests the list-aware
adapter added for gate.py (`bind_argv_to_interpreter`, living in the shared
module rather than reimplemented here) and, critically, tests it the way
the bug was actually found: by running a command under a HOSTILE PATH and
showing the bound form still resolves to the real interpreter while the
unbound form does not.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import _hermetic_exec, gate


def test_bind_argv_rewrites_bare_pytest():
    bound, hermetic = _hermetic_exec.bind_argv_to_interpreter(["pytest", "-q"])
    assert hermetic is True
    assert bound == [sys.executable, "-m", "pytest", "-q"]


def test_bind_argv_rewrites_python3_dash_m():
    bound, hermetic = _hermetic_exec.bind_argv_to_interpreter(
        ["python3", "-m", "mypy", "src", "tools/harness", "tests"]
    )
    assert hermetic is True
    assert bound == [sys.executable, "-m", "mypy", "src", "tools/harness", "tests"]


def test_bind_argv_leaves_non_python_commands_unchanged():
    argv = ["npm", "run", "lint"]
    bound, hermetic = _hermetic_exec.bind_argv_to_interpreter(argv)
    assert hermetic is False
    assert bound == argv


def test_bind_argv_empty_list_is_a_noop():
    assert _hermetic_exec.bind_argv_to_interpreter([]) == ([], False)


def test_run_developer_loop_executes_sys_executable_not_the_literal_python3(tmp_path, monkeypatch):
    """The command actually handed to subprocess must name sys.executable
    — an absolute path — never the bare string 'python3', which is exactly
    what would let PATH resolve it to a different interpreter."""
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    executed: list[list[str]] = []

    def _record(cmd: list[str], cwd: Path) -> tuple[int, str]:
        executed.append(cmd)
        return 0, "ok"

    monkeypatch.setattr(gate, "_run", _record)
    gate.run_developer_loop(dry_run=False)

    assert executed, "run_developer_loop executed no commands"
    for cmd in executed:
        assert cmd[0] != "python3", f"unbound literal 'python3' reached the executor: {cmd}"
        assert cmd[0] == sys.executable
        assert os.path.isabs(cmd[0])


def _make_hostile_python3(bin_dir: Path) -> Path:
    """A fake `python3` on PATH that is obviously NOT a real interpreter —
    it just echoes a distinctive marker and fails, so a test can tell
    whether it was ever actually invoked."""
    shim = bin_dir / "python3"
    shim.write_text(
        "#!/bin/sh\necho 'HOSTILE-SHIM-INVOKED: this is not a real interpreter' >&2\nexit 17\n",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return shim


def test_bound_command_ignores_a_hostile_path_python3(tmp_path, monkeypatch):
    """The exact reproduction shape of HAR-005, run for real: put a fake
    `python3` first on PATH that would visibly fail if invoked, then run
    the BOUND command under that same hostile PATH. It must still succeed
    and must never trigger the shim — because sys.executable is an
    absolute path, subprocess.run never consults PATH for it at all.
    Contrast: running the UNBOUND ['python3', '-m', 'pytest', '--version']
    under the identical PATH DOES hit the shim, reproducing HAR-005 to make
    the fix's necessity concrete rather than assumed."""
    bin_dir = tmp_path / "hostile_bin"
    bin_dir.mkdir()
    _make_hostile_python3(bin_dir)
    hostile_path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"

    unbound = ["python3", "-m", "pytest", "--version"]
    unbound_result = subprocess.run(
        unbound, env={**os.environ, "PATH": hostile_path}, capture_output=True, text=True
    )
    assert "HOSTILE-SHIM-INVOKED" in unbound_result.stderr, (
        "test setup is broken: the hostile shim was not reached by the unbound command, "
        "so this test cannot demonstrate anything about the fix"
    )

    bound, hermetic = _hermetic_exec.bind_argv_to_interpreter(["python3", "-m", "pytest", "--version"])
    assert hermetic is True
    bound_result = subprocess.run(
        bound, env={**os.environ, "PATH": hostile_path}, capture_output=True, text=True
    )
    assert "HOSTILE-SHIM-INVOKED" not in bound_result.stderr
    assert bound_result.returncode == 0, bound_result.stderr
