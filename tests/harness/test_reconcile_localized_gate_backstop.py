"""Batch integration X4 (2026-09-05): P-U10 x S9 — a `tier: cosmetic` task whose
diff is NOT behaviour-preserving is gate-localized by gate.py (it trusts the
DECLARED tier and writes `scope: localized`) and STILL blocked by check.py's
`analysis.tier_understated` (S9's verdict over the same task range).

The design, stated so nobody "fixes" it by teaching gate.py the ledger:
gate.py must not read the ledger beyond the task's own record
(test_gate_does_not_read_the_ledger.py), so it cannot and does not judge the
declaration; a localized PASS is not a false green because check.py's
blocking finding is the backstop — `verified` needs check to exit 0, and it
does not. One behavioural test drives BOTH tools over one fixture repo.

Real git plumbing in a throwaway repo under tmp_path; pytest/mypy/npm and
the proof runner are stubbed and recorded (P-U10's pattern), never run.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from tests.harness.test_check_cosmetic_tier import LITERAL_CHANGED, _cosmetic_fixture, _cosmetic_task
from tests.harness.test_reconcile_tier_understated import TASK_ID
from tools.harness import check, gate
from tools.harness._proof_runner import OUTCOME_FOR_REASON, ProofRun, ReasonCode

PENDING_GATES = {
    name: {"status": "pending", "evidence": None, "ran_at": None}
    for name in ("developer_loop", "agentic_loop", "browser_qa")
}


class _Recorder:
    """git runs for real (gate.py enumerates the task diff with it); every
    other command and every proof is recorded and reported as a pass."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.proofs: list[str] = []

    def run(self, cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
        if cmd[0] == "git":
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
            return proc.returncode, proc.stdout + proc.stderr
        self.commands.append(list(cmd))
        return 0, "ok"

    def run_proof(self, proof: str, repo_root: Path, *, require_narrow: bool = True) -> ProofRun:
        self.proofs.append(proof)
        return ProofRun(
            outcome=OUTCOME_FOR_REASON[ReasonCode.proof_passed],
            reason=ReasonCode.proof_passed,
            runner="pytest",
            target=proof,
            collected=1,
            passed=1,
            skipped=0,
            output_tail="1 passed",
            detail="stubbed",
        )


def _record(harness_dir: Path) -> dict[str, Any]:
    return dict(yaml.safe_load((harness_dir / "tasks" / f"{TASK_ID}.yaml").read_text(encoding="utf-8")))


def test_a_cosmetic_task_that_is_not_cosmetic_is_localized_by_gate_and_still_blocked_by_check(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # S9's fixture: one task commit changing a LITERAL in src/pkg/mod.py (VALUE = 1 -> 2)
    # alongside the task's own record — declared `tier: cosmetic`, no analysis file.
    repo, harness_dir, sha = _cosmetic_fixture(tmp_path, LITERAL_CHANGED)
    # No `risk:` key at all -> P-U10 localizes with zero sidecar proofs.
    _cosmetic_task(harness_dir, [sha], status="in-progress", gates=PENDING_GATES)
    tasks_dir = harness_dir / "tasks"

    recorder = _Recorder()
    monkeypatch.setattr(gate, "REPO_ROOT", repo)
    monkeypatch.setattr(gate, "TASKS_DIR", tasks_dir)
    monkeypatch.setattr(gate, "_run", recorder.run)
    monkeypatch.setattr(gate, "run_proof", recorder.run_proof, raising=False)
    monkeypatch.setattr(
        gate, "run_browser_qa", lambda dry_run, task_id=None: gate.GateResult(status="skipped", evidence="stubbed")
    )

    # 1. gate.py trusts the declaration: the developer_loop ran NARROW and says so.
    results = gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)
    dev = _record(harness_dir)["gates"]["developer_loop"]
    assert dev["scope"] == gate.LOCALIZED_SCOPE == "localized", dev
    assert results["developer_loop"].status == "pass", results["developer_loop"]
    assert recorder.proofs == []  # no sidecar -> zero proofs; only typecheck/lint ran
    assert not any(cmd[:2] == ["python3", "-m"] and "pytest" in cmd for cmd in recorder.commands), recorder.commands

    # 2. check.py is the backstop: the same range judged by the classifier is NOT
    #    behaviour-preserving, so the ledger self-check blocks — the localized
    #    pass above never becomes a `verified` task.
    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    understated = [f for f in findings if f.check_id == "analysis.tier_understated" and f.record == TASK_ID]
    assert understated and all(f.blocking for f in understated), [f for f in findings if f.blocking]
    assert "src/pkg/mod.py" in understated[0].message, understated[0].message
    # and the gate's own `scope: localized` stamp is schema-valid — the finding is the
    # tier verdict, not a side effect of gate.py writing something the schema refuses.
    assert not [f for f in findings if f.check_id == "schema.gate_scope"], findings
