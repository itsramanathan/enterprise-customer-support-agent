"""Direct tests for tools/harness/_gate_provenance.py — the single shared
definition of "genuine pass" and "fresh head_sha" used by both gate.py and
check.py. F2/F3 from the adversarial review (scratchpad/fable-review.md):
a gate missing provenance fields must not count as a pass, and the
ledger-only freshness exemption must cover ONLY `TASK-NNNN.yaml` task
records — not SCHEMA.yaml (defines what "pass" means) and not
`*.risk.yaml` (a claim can flip from blocking to accepted-risk).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from tools.harness import _gate_provenance as gp


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _head_sha(cwd: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_repo(path: Path) -> None:
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)


def _commit_all(path: Path, message: str) -> str:
    _git(["add", "."], path)
    _git(["commit", "-q", "-m", message], path)
    return _head_sha(path)


def _repo_with_base(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    (repo / ".harness" / "tasks").mkdir(parents=True)
    (repo / ".harness" / "tasks" / "TASK-0001.yaml").write_text("id: TASK-0001\n", encoding="utf-8")
    head = _commit_all(repo, "base")
    return repo, head


def test_freshness_exempts_task_record_commits(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    (repo / ".harness" / "tasks" / "TASK-0001.yaml").write_text("id: TASK-0001\nstatus: gated\n", encoding="utf-8")
    new_head = _commit_all(repo, "update TASK-0001.yaml")

    assert gp.recorded_head_is_fresh(head, new_head, repo) is True


def test_freshness_does_not_exempt_schema_yaml(tmp_path):
    """F3: SCHEMA.yaml defines the status vocabulary and entailment rule —
    changing it must invalidate verdicts recorded under the old rules."""
    repo, head = _repo_with_base(tmp_path)
    (repo / ".harness" / "tasks" / "SCHEMA.yaml").write_text("vocabularies: {}\n", encoding="utf-8")
    new_head = _commit_all(repo, "rewrite SCHEMA.yaml")

    assert gp.recorded_head_is_fresh(head, new_head, repo) is False


def test_freshness_does_not_exempt_risk_yaml(tmp_path):
    """F3: a *.risk.yaml claim can flip from `blocking` to `accepted-risk`
    — that changes what the verdict is evidence FOR, so it must invalidate."""
    repo, head = _repo_with_base(tmp_path)
    (repo / ".harness" / "tasks" / "TASK-0001.risk.yaml").write_text("evidence: []\n", encoding="utf-8")
    new_head = _commit_all(repo, "add TASK-0001.risk.yaml")

    assert gp.recorded_head_is_fresh(head, new_head, repo) is False


def test_freshness_does_not_exempt_tooling_changes(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    (repo / "tools").mkdir()
    (repo / "tools" / "harness").mkdir()
    (repo / "tools" / "harness" / "gate.py").write_text("# changed\n", encoding="utf-8")
    new_head = _commit_all(repo, "change gate.py")

    assert gp.recorded_head_is_fresh(head, new_head, repo) is False


def _genuine_gate(**overrides) -> dict:
    base = {
        "status": "pass",
        "base_sha": "abc123",
        "head_sha": "abc123",
        "tree_clean": True,
        "command": "pytest -q",
        "evidence": "131 passed",
        "evidence_digest": "deadbeef",
        "reviewer": None,
        "implementer": "implementer-agent",
        "ran_at": "2026-01-01T00:00:00Z",
    }
    base.update(overrides)
    return base


def test_developer_loop_missing_provenance_field_is_rejected(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    gate = {"status": "pass", "head_sha": head}  # F2: the exact forged shape
    ok, reason = gp.gate_is_valid_pass("developer_loop", gate, head, repo)
    assert ok is False
    assert "missing provenance field" in reason


def test_developer_loop_with_full_provenance_and_fresh_head_passes(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    gate = _genuine_gate(base_sha=head, head_sha=head)
    ok, reason = gp.gate_is_valid_pass("developer_loop", gate, head, repo)
    assert ok is True, reason


def test_agentic_loop_requires_reviewer_and_implementer_to_differ(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    gate = _genuine_gate(
        base_sha=head, head_sha=head, reviewer="implementer-agent", diff_sha256="x"
    )
    ok, reason = gp.gate_is_valid_pass("agentic_loop", gate, head, repo)
    assert ok is False
    assert "self-review" in reason


def test_agentic_loop_diff_sha256_must_match_real_diff(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    new_head = _commit_all(repo, "add app.py")
    gate = _genuine_gate(
        base_sha=head, head_sha=new_head, reviewer="reviewer-agent", diff_sha256="not-the-real-hash"
    )
    ok, reason = gp.gate_is_valid_pass("agentic_loop", gate, new_head, repo)
    assert ok is False
    assert "diff_sha256 mismatch" in reason


def test_agentic_loop_with_real_recomputed_diff_sha256_passes(tmp_path):
    import hashlib

    repo, head = _repo_with_base(tmp_path)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    new_head = _commit_all(repo, "add app.py")
    diff_out = subprocess.run(
        ["git", "diff", f"{head}..{new_head}"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    real_digest = hashlib.sha256(diff_out.encode("utf-8")).hexdigest()
    gate = _genuine_gate(
        base_sha=head, head_sha=new_head, reviewer="reviewer-agent", diff_sha256=real_digest
    )
    ok, reason = gp.gate_is_valid_pass("agentic_loop", gate, new_head, repo)
    assert ok is True, reason
