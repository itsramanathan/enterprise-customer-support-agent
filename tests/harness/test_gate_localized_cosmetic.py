"""Fix 16 U10 (docs/harness-fixes/16-analysis-before-change.md §3): a
`tier: cosmetic` task's developer_loop is LOCALIZED — lint + typecheck +
only the proofs whose path lies in the task diff — and the ledger shows
the narrower run as `gates.developer_loop.scope: localized` (SCHEMA.yaml
`vocabularies.gate_scope`, S3). Everything else runs the full, unchanged
command list (test_developer_loop_ci_parity.py pins it to python-ci.yml)
and writes no `scope` key at all (absent means full).

Boundaries these tests pin:
- The proof source is the task's OWN risk sidecar (`task.risk` ->
  `.harness/tasks/TASK-NNNN.risk.yaml`, evidence rows `proof:`), never
  `.harness/learned/` — gate.py must not read the ledger beyond the task
  record (test_gate_does_not_read_the_ledger.py's layering rule).
- The task diff is enumerated from the task's `commits:` (fix 04); a task
  whose diff cannot be enumerated (no commits, an unresolvable sha) or whose
  sidecar cannot be loaded falls back to the FULL loop — an absent diff is
  not an empty one, and a narrower gate on an unverifiable claim is
  fail-open.
- `tier` matches exactly: `Cosmetic` is `schema.tier` in check.py, and
  narrowing the gate on an invalid value would be fail-open.
- A SKIPPED-BLOCKING / infrastructure-unavailable proof is not a pass
  (R1's rule, one door over).

Real git plumbing runs in a throwaway repo under tmp_path; pytest/mypy/npm
and the proof runner are stubbed and RECORDED, never executed.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

from tools.harness import gate
from tools.harness._proof_runner import OUTCOME_FOR_REASON, ProofRun, ReasonCode

TASK_ID = "TASK-9999"
PYTEST_FULL = [sys.executable, "-m", "pytest", "-q"]
NPM_TEST = ["npm", "run", "test"]
NPM_LINT = ["npm", "run", "lint"]
NPM_TYPECHECK = ["npm", "run", "typecheck"]


def _git(args: list[str], cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _proof_run(reason: ReasonCode, target: str) -> ProofRun:
    return ProofRun(
        outcome=OUTCOME_FOR_REASON[reason],
        reason=reason,
        runner="pytest",
        target=target,
        collected=1,
        passed=1 if reason is ReasonCode.proof_passed else 0,
        skipped=0,
        output_tail="1 passed" if reason is ReasonCode.proof_passed else "SKIPPED-BLOCKING: compose Postgres unavailable",
        detail="stubbed",
    )


def _write_task(tasks_dir: Path, *, tier: str | None, commits: list[str], risk: str | None) -> None:
    task: dict = {
        "id": TASK_ID,
        "status": "in-progress",
        "agent": "implementer-agent",
        "risk": risk,
        "commits": commits,
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
    }
    if tier is not None:
        task["tier"] = tier
    (tasks_dir / f"{TASK_ID}.yaml").write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")


def _write_sidecar(tasks_dir: Path, proofs: list[str]) -> None:
    risk = {
        "id": TASK_ID,
        "surfaces": [
            {
                "id": "S1",
                "evidence": [{"claim": f"claim {i}", "proof": proof, "kind": "unit"} for i, proof in enumerate(proofs)],
            }
        ],
    }
    (tasks_dir / f"{TASK_ID}.risk.yaml").write_text(yaml.safe_dump(risk, sort_keys=False), encoding="utf-8")


class _Recorder:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.proofs: list[str] = []
        self.proof_reason = ReasonCode.proof_passed

    def run(self, cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
        if cmd[0] == "git":
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
            return proc.returncode, proc.stdout + proc.stderr
        self.commands.append(list(cmd))
        return 0, "ok"

    def run_proof(self, proof: str, repo_root: Path, *, require_narrow: bool = True) -> ProofRun:
        self.proofs.append(proof)
        return _proof_run(self.proof_reason, proof)


def _setup(
    tmp_path: Path,
    monkeypatch,
    *,
    tier: str | None = "cosmetic",
    sidecar_proofs: list[str] | None = None,
    record_commits: bool = True,
    risk: str | None = f"{TASK_ID}.risk.yaml",
) -> tuple[Path, Path, _Recorder]:
    """A real git repo whose second commit is the task's cosmetic change
    (a docstring in tests/test_x.py plus a comment in src/foo.py). Returns
    (repo, tasks_dir, recorder)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)
    (repo / "tests").mkdir()
    (repo / "src").mkdir()
    (repo / "frontend").mkdir()
    (repo / "frontend" / "package.json").write_text("{}", encoding="utf-8")
    (repo / "tests" / "test_x.py").write_text('"""teh docstring"""\n\n\ndef test_x():\n    assert True\n', encoding="utf-8")
    (repo / "tests" / "test_other.py").write_text("def test_other():\n    assert True\n", encoding="utf-8")
    (repo / "src" / "foo.py").write_text("# a commnet\nX = 1\n", encoding="utf-8")
    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    _write_task(tasks_dir, tier=tier, commits=[], risk=risk)
    if sidecar_proofs is not None:
        _write_sidecar(tasks_dir, sidecar_proofs)
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "init"], repo)

    (repo / "tests" / "test_x.py").write_text('"""the docstring"""\n\n\ndef test_x():\n    assert True\n', encoding="utf-8")
    (repo / "src" / "foo.py").write_text("# a comment\nX = 1\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "cosmetic: typos"], repo)
    sha = _git(["rev-parse", "HEAD"], repo)
    _write_task(tasks_dir, tier=tier, commits=[sha] if record_commits else [], risk=risk)
    _git(["add", "."], repo)
    _git(["commit", "-q", "--allow-empty", "-m", "ledger: record commit"], repo)

    recorder = _Recorder()
    monkeypatch.setattr(gate, "REPO_ROOT", repo)
    monkeypatch.setattr(gate, "TASKS_DIR", tasks_dir)
    monkeypatch.setattr(gate, "_run", recorder.run)
    monkeypatch.setattr(gate, "run_proof", recorder.run_proof, raising=False)
    monkeypatch.setattr(
        gate, "run_browser_qa", lambda dry_run, task_id=None: gate.GateResult(status="skipped", evidence="stubbed")
    )
    return repo, tasks_dir, recorder


def _developer_loop_block(tasks_dir: Path) -> dict:
    return yaml.safe_load((tasks_dir / f"{TASK_ID}.yaml").read_text(encoding="utf-8"))["gates"]["developer_loop"]


def _full_command_list(repo: Path) -> list[list[str]]:
    return list(gate.BACKEND_DEV_LOOP_COMMANDS) + [NPM_LINT, NPM_TYPECHECK, NPM_TEST]


def test_cosmetic_task_runs_typecheck_lint_and_only_diff_proofs_and_records_localized_scope(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(
        tmp_path, monkeypatch, sidecar_proofs=["tests/test_x.py::test_x", "tests/test_other.py::test_other"]
    )
    results = gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert block.get("scope") == "localized", block
    assert results["developer_loop"].status == "pass"
    # Only the proof whose path lies in the task diff ran.
    assert rec.proofs == ["tests/test_x.py::test_x"]
    # Typecheck + lint ran; the full pytest suite and the frontend test suite did not.
    mypy = [cmd for cmd in gate.BACKEND_DEV_LOOP_COMMANDS if "mypy" in cmd][0]
    assert mypy in rec.commands
    assert NPM_LINT in rec.commands and NPM_TYPECHECK in rec.commands
    assert PYTEST_FULL not in rec.commands
    assert NPM_TEST not in rec.commands
    # The narrower run is legible from the recorded command and evidence.
    assert "tests/test_x.py::test_x" in block["command"]
    assert "localized" in block["evidence"]


def test_cosmetic_task_with_no_diff_proofs_still_runs_typecheck_and_lint(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=["tests/test_other.py::test_other"])
    gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert block.get("scope") == "localized", block
    assert rec.proofs == []
    assert PYTEST_FULL not in rec.commands
    assert any("mypy" in cmd for cmd in rec.commands)


def test_cosmetic_task_without_commits_runs_the_full_loop_and_writes_no_scope(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=["tests/test_x.py::test_x"], record_commits=False)
    gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert "scope" not in block, block
    assert rec.commands == _full_command_list(repo)
    assert rec.proofs == []
    assert "not localized" in block["evidence"]


def test_cosmetic_task_with_unresolvable_commit_runs_the_full_loop(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=["tests/test_x.py::test_x"])
    _write_task(tasks_dir, tier="cosmetic", commits=["deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"], risk=f"{TASK_ID}.risk.yaml")
    gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert "scope" not in block, block
    assert rec.commands == _full_command_list(repo)
    assert "not localized" in block["evidence"]


def test_cosmetic_task_with_unloadable_sidecar_runs_the_full_loop(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=None)
    # `risk:` names a sidecar that does not exist — the claim "every declared
    # proof touching the diff ran" is unverifiable, so the gate must not narrow.
    gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert "scope" not in block, block
    assert rec.commands == _full_command_list(repo)
    assert "not localized" in block["evidence"]


def test_cosmetic_task_with_no_risk_sidecar_declared_is_localized_with_zero_proofs(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=None, risk=None)
    gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert block.get("scope") == "localized", block
    assert rec.proofs == []
    assert PYTEST_FULL not in rec.commands


def test_non_cosmetic_task_command_list_is_unchanged_and_writes_no_scope(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, tier=None, sidecar_proofs=["tests/test_x.py::test_x"])
    gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert "scope" not in block, block
    assert rec.commands == _full_command_list(repo)
    assert rec.proofs == []


def test_tier_match_is_exact_not_casefolded(tmp_path, monkeypatch):
    """`Cosmetic` is `schema.tier` in check.py; narrowing the gate on an
    invalid declaration would be fail-open."""
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, tier="Cosmetic", sidecar_proofs=["tests/test_x.py::test_x"])
    gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    block = _developer_loop_block(tasks_dir)
    assert "scope" not in block, block
    assert rec.commands == _full_command_list(repo)


def test_cosmetic_dry_run_lists_the_localized_plan_without_running_anything(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=["tests/test_x.py::test_x"])
    results = gate.run_gates_for_task(TASK_ID, dry_run=True, tasks_dir=tasks_dir)

    dev = results["developer_loop"]
    assert dev.status == "pending"
    assert "tests/test_x.py::test_x" in dev.evidence
    assert "localized" in dev.evidence
    assert rec.proofs == [] and rec.commands == []
    # dry-run never writes.
    assert _developer_loop_block(tasks_dir)["status"] == "pending"


def test_cosmetic_skipped_blocking_proof_is_not_a_pass(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=["tests/test_x.py::test_x"])
    rec.proof_reason = ReasonCode.infrastructure_unavailable
    results = gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    assert rec.proofs == ["tests/test_x.py::test_x"]
    assert results["developer_loop"].status == "fail"
    assert results["developer_loop"].reason_code == ReasonCode.infrastructure_unavailable.value
    assert _developer_loop_block(tasks_dir)["status"] == "fail"


def test_cosmetic_failed_proof_fails_the_gate(tmp_path, monkeypatch):
    repo, tasks_dir, rec = _setup(tmp_path, monkeypatch, sidecar_proofs=["tests/test_x.py::test_x"])
    rec.proof_reason = ReasonCode.proof_failed
    results = gate.run_gates_for_task(TASK_ID, tasks_dir=tasks_dir)

    assert results["developer_loop"].status == "fail"
    assert results["developer_loop"].reason_code == ReasonCode.proof_failed.value
