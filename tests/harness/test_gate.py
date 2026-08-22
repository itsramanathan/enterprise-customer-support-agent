"""gate.py must never fake a gate it did not run: browser_qa records
`skipped` (not `pass`) when Playwright is absent, and agentic_loop can never
be `pass` since this script cannot certify human/agent review."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

import yaml

from tools.harness import gate


def test_browser_qa_skips_when_no_e2e_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    result = gate.run_browser_qa(dry_run=False)
    assert result.status == "skipped"
    assert "does not exist" in result.evidence
    assert result.status != "pass"


def test_browser_qa_dry_run_does_not_execute(tmp_path, monkeypatch):
    (tmp_path / "e2e").mkdir()
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    result = gate.run_browser_qa(dry_run=True)
    assert result.status == "pending"
    assert "[dry-run]" in result.evidence


def test_browser_qa_runs_headed(tmp_path, monkeypatch):
    """The browser gate must drive a real, visible browser. Headless can pass
    on rendering, focus and visibility failures that a compositor would
    expose, and INV-QA-0001 exists because green automated gates are not
    evidence a user-facing outcome works. Asserted on the dry-run command so
    this holds without launching a browser in the unit suite."""
    (tmp_path / "e2e").mkdir()
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    result = gate.run_browser_qa(dry_run=True)
    assert "--headed" in result.evidence


def test_browser_qa_runs_single_worker(tmp_path, monkeypatch):
    """Headed workers open real windows that steal focus from each other, so
    parallelism turns into flake the moment the run is visible."""
    (tmp_path / "e2e").mkdir()
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    result = gate.run_browser_qa(dry_run=True)
    assert "--workers=1" in result.evidence


def test_agentic_loop_is_never_pass():
    result = gate.run_agentic_loop(dry_run=False)
    assert result.status == "pending"
    assert result.status != "pass"
    assert "cannot be certified by this script" in result.evidence


def test_agentic_loop_dry_run_is_also_never_pass():
    result = gate.run_agentic_loop(dry_run=True)
    assert result.status != "pass"


def test_developer_loop_dry_run_lists_commands_without_running(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    result = gate.run_developer_loop(dry_run=True)
    assert result.status == "pending"
    assert "pytest -q" in result.evidence
    assert "mypy src" in result.evidence
    # no frontend/package.json in tmp_path -> npm commands must not appear
    assert "npm" not in result.evidence


def _make_task_file(path: Path) -> None:
    task = {
        "id": "TASK-9999",
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
        "updated_at": "1970-01-01T00:00:00Z",
    }
    path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")


def test_run_gates_for_task_writes_results_without_faking_pass(tmp_path, monkeypatch):
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    task_path = tasks_dir / "TASK-9999.yaml"
    _make_task_file(task_path)

    # No e2e/, no frontend -> developer_loop actually runs pytest/mypy against
    # an empty tmp repo root, which is not what we want to execute for real
    # in a unit test. Point REPO_ROOT at tmp_path but stub out the expensive
    # command runner so only the wiring (never faking pass) is under test.
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(gate, "TASKS_DIR", tasks_dir)
    monkeypatch.setattr(gate, "_run", lambda cmd, cwd: (1, "boom"))

    results = gate.run_gates_for_task("TASK-9999", dry_run=False)

    assert results["agentic_loop"].status == "pending"
    assert results["browser_qa"].status == "skipped"
    assert results["developer_loop"].status == "fail"  # _run stubbed to fail

    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"
    assert written["gates"]["browser_qa"]["status"] == "skipped"
    assert written["gates"]["agentic_loop"]["status"] != "pass"
