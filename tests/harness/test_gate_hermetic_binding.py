"""HAR-005, gate.py's side: `BACKEND_DEV_LOOP_COMMANDS` used to record
`["python3", "-m", "pytest", "-q"]`. `python3` is PATH-resolved — a policy,
not an interpreter — the same exposure check.py already had and fixed via
tools/harness/_hermetic_exec.bind_to_interpreter for its (string-form,
recorded-by-someone-else) `proof.command`. gate.py's commands are lists it
builds itself, so there was never an interpreter to recover: the fix is to
name `sys.executable` directly in BACKEND_DEV_LOOP_COMMANDS, no adapter and
no shared-module rewriting involved (a list-aware variant of
`bind_to_interpreter` was tried first and rejected — see gate.py's
BACKEND_DEV_LOOP_COMMANDS comment — because it would have been shared
machinery for a problem this call site does not have).

This tests it the way the bug was actually found, per the team lead's ask:
by running a command under a HOSTILE PATH and showing the direct-bound
form still resolves to the real interpreter while a naive `python3`-named
form does not.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import gate


def test_backend_dev_loop_commands_name_sys_executable_directly():
    """No 'python3', no 'python' — every backend command's interpreter
    token is the absolute sys.executable path itself."""
    for cmd in gate.BACKEND_DEV_LOOP_COMMANDS:
        assert cmd[0] == sys.executable
        assert os.path.isabs(cmd[0])
        assert cmd[0] not in ("python3", "python")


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


def test_run_developer_loop_records_interpreter_provenance(tmp_path, monkeypatch):
    """A future reader must be able to tell which interpreter produced a
    passing developer_loop claim — the field that would have let HAR-005
    be diagnosed in seconds instead of five confused runs."""
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(gate, "_run", lambda cmd, cwd: (0, "ok"))
    result = gate.run_developer_loop(dry_run=False)
    assert f"interpreter: {sys.executable}" in result.evidence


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


def test_bound_command_ignores_a_hostile_path_python3(tmp_path):
    """The exact reproduction shape of HAR-005, run for real: put a fake
    `python3` first on PATH that would visibly fail if invoked, then run
    gate.py's ACTUAL BACKEND_DEV_LOOP_COMMANDS entry (sys.executable-named)
    under that same hostile PATH. It must still succeed and must never
    trigger the shim — because sys.executable is an absolute path,
    subprocess.run never consults PATH for it at all. Contrast: running the
    NAIVE `['python3', '-m', 'pytest', '--version']` under the identical
    PATH DOES hit the shim, reproducing HAR-005 to make the fix's necessity
    concrete rather than assumed."""
    bin_dir = tmp_path / "hostile_bin"
    bin_dir.mkdir()
    _make_hostile_python3(bin_dir)
    hostile_path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"

    naive = ["python3", "-m", "pytest", "--version"]
    naive_result = subprocess.run(
        naive, env={**os.environ, "PATH": hostile_path}, capture_output=True, text=True
    )
    assert "HOSTILE-SHIM-INVOKED" in naive_result.stderr, (
        "test setup is broken: the hostile shim was not reached by the naive command, "
        "so this test cannot demonstrate anything about the fix"
    )

    bound_pytest_cmd = next(cmd for cmd in gate.BACKEND_DEV_LOOP_COMMANDS if "pytest" in cmd)
    bound_result = subprocess.run(
        [*bound_pytest_cmd[:-1], "--version"],  # keep the interpreter+module, swap -q for --version
        env={**os.environ, "PATH": hostile_path},
        capture_output=True,
        text=True,
    )
    assert "HOSTILE-SHIM-INVOKED" not in bound_result.stderr
    assert bound_result.returncode == 0, bound_result.stderr
