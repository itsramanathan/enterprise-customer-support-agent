"""Fix 18-A: a browser_qa FAIL loses its own diagnostic detail.

Two real losses, live this session on TASK-0007: `browser_qa.evidence` keeps
only ~EVIDENCE_LIMIT chars of Playwright's combined stdout+stderr (the
failure summary and stack trace live at the END of that output, so a
head-only truncation throws away exactly the part a human needs), and
`e2e/test-results/` (traces, retain-on-failure) is silently overwritten by
the very next run — so a spec that failed in 322ms left nothing anyone
could diagnose after the fact.

This fixes it two ways:
  - `_truncate` now keeps the FIRST and LAST `limit` chars, not just the
    first (see test_truncate_keeps_both_head_and_tail_of_long_evidence).
  - On a genuine browser_qa FAIL (never on PASS), `run_browser_qa` copies
    the full untruncated stdout+stderr and the entire `test-results/` tree
    into a durable, gitignored `.harness/evidence/<task_id>-<run_id>/`
    directory, and records `{path, sha256_of_stdout, file_count}` as
    `evidence_artifacts` in the ledger's browser_qa gate block.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tools.harness import gate as gate_module


def _stub_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake_identity(dsn: str) -> str | None:
        return None

    monkeypatch.setattr(gate_module, "_resolve_database_identity", _fake_identity)


def _stub_conditions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        gate_module,
        "observe_conditions",
        lambda *a, **k: {"available": False, "reason": "no db in this fixture", "row_counts": {}},
    )


# --- _truncate: head+tail, not head-only -------------------------------------


def test_truncate_keeps_both_head_and_tail_of_long_evidence() -> None:
    head = "H" * 20
    tail = "T" * 20
    middle = "M" * 500
    text = head + middle + tail

    truncated = gate_module._truncate(text, limit=20)

    assert truncated.startswith(head), "the first `limit` chars must survive truncation"
    assert truncated.endswith(tail), (
        "the last `limit` chars must also survive — a Playwright/pytest failure summary lives "
        "at the END of the output, and a head-only truncation silently discards it"
    )
    assert "M" * 500 not in truncated, "the untruncated middle must actually be dropped"
    assert len(truncated) < len(text)


def test_truncate_leaves_short_text_untouched() -> None:
    text = "short output, well under the limit"
    assert gate_module._truncate(text, limit=1000) == text


# --- run_browser_qa: artifact preservation on FAIL only ----------------------


def test_browser_qa_fail_preserves_full_stdout_and_test_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate_module, "REPO_ROOT", tmp_path)
    e2e_dir = tmp_path / "e2e"
    e2e_dir.mkdir()
    test_results = e2e_dir / "test-results"
    trace_dir = test_results / "environment-identity-spec-ts"
    trace_dir.mkdir(parents=True)
    (trace_dir / "trace.zip").write_bytes(b"fake-trace-bytes")

    monkeypatch.setenv("E2E_RUN_ID", "cafef00d")
    # Long enough that a head-only OR head+tail truncation both drop the
    # middle — this test cares that the FULL text lands on disk, not just
    # that evidence (in the ledger) grew a tail.
    long_output = ("HEAD" * 2000) + "\n...failure summary at the end...\n" + ("TAIL" * 2000)
    monkeypatch.setattr(gate_module, "_run", lambda cmd, cwd, env=None: (1, long_output))
    _stub_conditions(monkeypatch)
    _stub_identity(monkeypatch)

    result = gate_module.run_browser_qa(dry_run=False, task_id="TASK-9001")

    assert result.status == "fail"
    dest = tmp_path / ".harness" / "evidence" / "TASK-9001-cafef00d"
    assert dest.is_dir(), f"expected a durable evidence dir at {dest}"

    stdout_path = dest / "stdout.txt"
    assert stdout_path.is_file(), "full stdout+stderr must be preserved as a file, not just truncated evidence"
    assert stdout_path.read_text(encoding="utf-8") == long_output, (
        "the preserved stdout must be the FULL, untruncated output"
    )

    copied_trace = dest / "test-results" / "environment-identity-spec-ts" / "trace.zip"
    assert copied_trace.is_file(), "the entire e2e/test-results/ tree must be copied, not just stdout"
    assert copied_trace.read_bytes() == b"fake-trace-bytes"

    assert result.evidence_artifacts is not None
    assert result.evidence_artifacts["path"] == str(dest.relative_to(tmp_path))
    import hashlib

    assert result.evidence_artifacts["sha256_of_stdout"] == hashlib.sha256(
        long_output.encode("utf-8")
    ).hexdigest()
    assert result.evidence_artifacts["file_count"] >= 2  # stdout.txt + trace.zip at least


def test_browser_qa_pass_preserves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_module, "REPO_ROOT", tmp_path)
    e2e_dir = tmp_path / "e2e"
    e2e_dir.mkdir()
    (e2e_dir / "test-results").mkdir()

    monkeypatch.setenv("E2E_RUN_ID", "deadbeef")
    monkeypatch.setattr(gate_module, "_run", lambda cmd, cwd, env=None: (0, "ok"))
    _stub_conditions(monkeypatch)
    _stub_identity(monkeypatch)

    result = gate_module.run_browser_qa(dry_run=False, task_id="TASK-9002")

    assert result.status == "pass"
    assert result.evidence_artifacts is None, "a PASS must copy nothing — only a FAIL is undiagnosable later"
    evidence_root = tmp_path / ".harness" / "evidence"
    assert not evidence_root.exists() or not any(evidence_root.iterdir()), (
        "run_browser_qa created an evidence directory on a PASS — it must copy nothing"
    )


def test_browser_qa_without_task_id_still_runs_but_preserves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backward compatibility: existing callers that don't pass task_id
    (dry-run planning, ad-hoc invocations) must not crash — they simply
    get no artifact preservation, since there is no task to name the
    directory after."""
    monkeypatch.setattr(gate_module, "REPO_ROOT", tmp_path)
    (tmp_path / "e2e").mkdir()
    monkeypatch.setenv("E2E_RUN_ID", "0ff1ce00")
    monkeypatch.setattr(gate_module, "_run", lambda cmd, cwd, env=None: (1, "boom"))
    _stub_conditions(monkeypatch)
    _stub_identity(monkeypatch)

    result = gate_module.run_browser_qa(dry_run=False)

    assert result.status == "fail"
    assert result.evidence_artifacts is None


# --- end-to-end through _write_results: evidence_artifacts lands in the ledger


import subprocess


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _setup_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)
    (repo / "e2e").mkdir()
    (repo / "e2e" / ".keep").write_text("", encoding="utf-8")
    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_id = "TASK-9003"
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
    (tasks_dir / f"{task_id}.yaml").write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "init"], repo)

    monkeypatch.setattr(gate_module, "REPO_ROOT", repo)
    monkeypatch.setattr(gate_module, "TASKS_DIR", tasks_dir)
    return repo, tasks_dir, task_id


def test_write_results_records_evidence_artifacts_on_a_real_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, tasks_dir, task_id = _setup_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("E2E_RUN_ID", "abc99999")

    def fake_run(cmd: list[str], cwd: Path, env=None):  # type: ignore[no-untyped-def]
        if cmd and cmd[0] in ("npx", "playwright"):
            return 1, "spec failed in 322ms\n" + ("x" * 10000)
        return 0, "ok"

    monkeypatch.setattr(gate_module, "_run", fake_run)
    _stub_conditions(monkeypatch)
    _stub_identity(monkeypatch)

    gate_module.run_gates_for_task(task_id, dry_run=False, tasks_dir=tasks_dir)

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    browser_qa = written["gates"]["browser_qa"]
    assert browser_qa["status"] == "fail"
    artifacts = browser_qa.get("evidence_artifacts")
    assert artifacts is not None, "a FAIL must record evidence_artifacts in the ledger's browser_qa block"
    assert artifacts["path"] == f".harness/evidence/{task_id}-abc99999"
    assert (repo / artifacts["path"] / "stdout.txt").is_file()
