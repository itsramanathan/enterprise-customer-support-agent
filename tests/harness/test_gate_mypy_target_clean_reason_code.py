"""Fix 15 (found during the fix14 re-gate): two independent gaps in
gate.py's developer_loop, both real, both exposed by the SAME re-gate run.

1. `gate.BACKEND_DEV_LOOP_COMMANDS`'s mypy entry — `sys.executable -m mypy
   src tools/harness tests` — was not actually clean at HEAD when the
   re-gate ran it: `tests/invariants/_discovery.py`'s relative import
   `from ._frontend_discovery import iter_page_routes` resolves to module
   name `invariants._frontend_discovery` (mypy walks up from that file only
   while `__init__.py` exists, and `tests/` itself has none), while
   `tools/harness/_assertions.py`'s absolute `from
   tests.invariants._frontend_discovery import ...` resolves the SAME file
   to `tests.invariants._frontend_discovery` — two module names for one
   file, which mypy refuses outright ("Source file found twice under
   different module names"), aborting before it reaches any other file.
   `test_gates_own_mypy_command_is_clean_at_head` below runs the gate's
   OWN command constant (not a hand-copied string) via subprocess and
   proves it exits 0.

2. `run_developer_loop` computes a per-gate `reason_code` (the WORST of
   its commands' ReasonCodes — see `_worst_reason_code`) and returns it on
   `GateResult.reason_code`. But `_write_results` builds the on-disk
   `gates.developer_loop` dict by hand, listing `status`, `base_sha`,
   `head_sha`, `tree_clean`, `command`, `evidence`, `evidence_digest`,
   `conditions`, `reviewer`, `implementer`, `ran_at` — `reason_code` is
   never in that list, so it is silently dropped on every write, even
   though SCHEMA.yaml (line ~230) declares it as a real field on this gate
   block. `test_a_failing_non_pytest_command_records_a_reason_code_in_the_
   written_ledger` below proves a failing mypy command produces a non-None
   `GateResult.reason_code` (the computation is fine) that never survives
   the write to disk (the bug).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import gate


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def test_gates_own_mypy_command_is_clean_at_head() -> None:
    """Runs `gate.BACKEND_DEV_LOOP_COMMANDS`'s actual mypy entry — imported,
    never hand-copied — exactly as run_developer_loop would invoke it, from
    the real repo root. This is the honest reproduction of what the re-gate
    saw: developer_loop FAIL on all three tasks because this command was
    not clean, despite `mypy src tools` (a narrower target) being clean."""
    mypy_commands = [cmd for cmd in gate.BACKEND_DEV_LOOP_COMMANDS if "mypy" in cmd]
    assert mypy_commands, "gate.BACKEND_DEV_LOOP_COMMANDS has no mypy invocation to test"
    mypy_cmd = mypy_commands[0]

    proc = subprocess.run(mypy_cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=600)

    assert proc.returncode == 0, (
        f"gate.py's own developer_loop mypy command ({' '.join(mypy_cmd)}) is not clean at "
        f"HEAD:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )


def test_a_failing_non_pytest_command_records_a_reason_code_in_the_written_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing mypy step (a non-pytest command) inside developer_loop
    must leave a non-None `reason_code` on the WRITTEN ledger gate block —
    not merely on the in-memory GateResult run_developer_loop returns.
    SCHEMA.yaml documents `gates.developer_loop.reason_code` as a real
    field; a reader of the ledger (a future agent, check.py, a human)
    cannot tell a runner crash from a product failure if the field that
    exists to distinguish them was never written."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")

    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_id = "TASK-9999"
    task_path = tasks_dir / f"{task_id}.yaml"
    task = {
        "id": task_id,
        "agent": "implementer-agent",
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
        "updated_at": "1970-01-01T00:00:00Z",
    }
    task_path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "init"], repo)

    monkeypatch.setattr(gate, "REPO_ROOT", repo)
    monkeypatch.setattr(gate, "TASKS_DIR", tasks_dir)

    def _fake_run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
        if cmd[0] == "git":
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
            return proc.returncode, proc.stdout + proc.stderr
        if "pytest" in cmd:
            return 0, "3 passed"
        if "mypy" in cmd:
            return 1, "fake_module.py: error: something is wrong\nFound 1 error in 1 file"
        return 0, "ok"

    monkeypatch.setattr(gate, "_run", _fake_run)

    result = gate.run_developer_loop(dry_run=False)
    assert result.status == "fail"
    assert result.reason_code is not None, (
        "run_developer_loop itself did not compute a reason_code for a failing non-pytest "
        "command — that part is a separate bug from the write-path one this test targets."
    )

    gate._write_results(
        task_id,
        {
            "developer_loop": result,
            "browser_qa": gate.GateResult(status="skipped", evidence="no e2e/ dir"),
        },
        tasks_dir=tasks_dir,
    )

    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    dev_loop = written["gates"]["developer_loop"]
    assert dev_loop.get("reason_code") is not None, (
        "run_developer_loop computed a real reason_code "
        f"({result.reason_code!r}) but _write_results wrote "
        f"{dev_loop.get('reason_code')!r} to the ledger — the field is silently dropped."
    )
    # SCHEMA.yaml scopes reason_code to developer_loop only — browser_qa
    # must not gain the key at all (run_browser_qa never sets it, so an
    # always-None key there would be pure schema noise).
    assert "reason_code" not in written["gates"]["browser_qa"], (
        "browser_qa gained a reason_code key — SCHEMA.yaml scopes this field to "
        "developer_loop only."
    )
