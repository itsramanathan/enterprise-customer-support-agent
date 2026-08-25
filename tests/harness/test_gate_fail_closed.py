"""gate.py's `main()` must be fail-closed: it exits nonzero unless every
required gate — developer_loop, agentic_loop, browser_qa — is `pass` with a
fresh `head_sha` (equal to current git HEAD). `pending` and `skipped` are
failures, not passes. agentic_loop is never written by gate.py (review.py
owns it, see test_review.py) — gate.py only reads whatever verdict is
already on disk to decide the exit code.

These tests use a scripted, throwaway git repo under tmp_path so they never
depend on this repo's live state.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

import yaml

from tools.harness import gate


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


def _write_task(tasks_dir: Path, task_id: str, agentic_loop: dict) -> None:
    task_path = tasks_dir / f"{task_id}.yaml"
    task = {
        "id": task_id,
        "agent": "implementer-agent",
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": agentic_loop,
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
        "updated_at": "1970-01-01T00:00:00Z",
    }
    task_path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")


PENDING = {"status": "pending", "evidence": None, "ran_at": None}


def _passing_agentic_loop(head_sha: str) -> dict:
    return {
        "status": "pass",
        "base_sha": head_sha,
        "head_sha": head_sha,
        "tree_clean": True,
        "command": "review.py",
        "evidence": "looks good",
        "evidence_digest": "x",
        "diff_sha256": "y",
        "reviewer": "reviewer-agent",
        "implementer": "implementer-agent",
        "ran_at": "2026-01-01T00:00:00Z",
    }


def _setup(tmp_path, monkeypatch, e2e: bool = True):
    """Build a real git repo with a tasks/ dir and (optionally) an e2e/
    dir, and patch gate.py to run inside it. Real dev-loop/browser commands
    are stubbed (fast, deterministic); real `git` plumbing always runs for
    real so provenance fields are genuine. Returns
    (repo, tasks_dir, task_id, head)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_id = "TASK-9999"
    if e2e:
        (repo / "e2e").mkdir()
        (repo / "e2e" / ".keep").write_text("", encoding="utf-8")
    _write_task(tasks_dir, task_id, PENDING)
    head = _commit_all(repo, "init")

    def _stub_run(cmd: list[str], cwd: Path) -> tuple[int, str]:
        # Real git plumbing must still run for real (gate.py's own
        # provenance computation depends on it); only the expensive dev-loop
        # / browser commands (pytest, mypy, npx playwright) are stubbed.
        if cmd[0] == "git":
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
            return proc.returncode, proc.stdout + proc.stderr
        return 0, "ok"

    monkeypatch.setattr(gate, "REPO_ROOT", repo)
    monkeypatch.setattr(gate, "TASKS_DIR", tasks_dir)
    monkeypatch.setattr(gate, "_run", _stub_run)
    return repo, tasks_dir, task_id, head


def test_gate_exits_1_when_agentic_loop_is_pending(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    # agentic_loop is still the PENDING stub from _setup's initial commit.
    rc = gate.main([task_id])
    assert rc != 0


def test_gate_exits_1_when_browser_qa_is_skipped(tmp_path, monkeypatch):
    # No e2e/ dir -> browser_qa is recorded `skipped`, never `pass`, even
    # though agentic_loop is a fresh pass.
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch, e2e=False)
    _write_task(tasks_dir, task_id, _passing_agentic_loop(head))

    rc = gate.main([task_id])
    assert rc != 0


def test_gate_exits_1_when_agentic_loop_head_sha_is_stale(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    # Seed a verdict pinned to `head`, then land a NEW commit afterward —
    # the verdict's head_sha no longer equals current HEAD, so it must stop
    # counting as a pass, even though its status is `pass`.
    _write_task(tasks_dir, task_id, _passing_agentic_loop(head))
    (repo / "CHANGE.md").write_text("more work\n", encoding="utf-8")
    _commit_all(repo, "more work")

    rc = gate.main([task_id])
    assert rc != 0


def test_gate_exits_0_only_when_all_required_gates_pass_fresh(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    # agentic_loop already recorded pass, pinned to the current (and only)
    # commit. developer_loop/browser_qa are computed fresh by this same call
    # (via the stubbed _run returning 0 = pass) — their head_sha is set to
    # whatever `git rev-parse HEAD` returns right now, which is this same
    # commit, so all three line up.
    _write_task(tasks_dir, task_id, _passing_agentic_loop(head))

    rc = gate.main([task_id])
    assert rc == 0

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    assert written["gates"]["developer_loop"]["status"] == "pass"
    assert written["gates"]["developer_loop"]["head_sha"] == head
    assert written["gates"]["browser_qa"]["status"] == "pass"
    assert written["gates"]["browser_qa"]["head_sha"] == head
    # gate.py must never have touched agentic_loop's recorded verdict.
    assert written["gates"]["agentic_loop"]["status"] == "pass"
    assert written["gates"]["agentic_loop"]["head_sha"] == head


def test_ledger_commit_does_not_self_invalidate_but_source_commit_does(tmp_path, monkeypatch):
    """The regression this test guards against: recording a verdict (or
    gate.py's own results) requires a commit, and that commit necessarily
    touches only `.harness/tasks/**`. If freshness required byte-for-byte
    head_sha equality against current HEAD, THAT VERY COMMIT would
    immediately stale out the verdict it just recorded, and no committed
    state could ever pass gate.py — a permanently-red trap identical in
    shape to the tree_clean one, just displaced by one commit. Round trip:
    commit the ledger -> still exit 0. Commit a real source change on top
    -> now exit 1."""
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    _write_task(tasks_dir, task_id, _passing_agentic_loop(head))
    # This commit touches ONLY the task ledger file.
    ledger_commit = _commit_all(repo, "record agentic_loop verdict")
    assert ledger_commit != head

    rc = gate.main([task_id])
    assert rc == 0, "a ledger-only commit after the verdict must not stale it out"

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["head_sha"] == head  # untouched, still the original pin
    assert written["gates"]["developer_loop"]["head_sha"] == ledger_commit  # fresh, matches real HEAD

    # gate.py's own write above also dirtied the ledger file again (new
    # ran_at/evidence for developer_loop/browser_qa) — commit that too, so
    # this is still a ledger-only commit chain.
    ledger_commit_2 = _commit_all(repo, "record dev/browser loop results")
    assert ledger_commit_2 != ledger_commit

    rc = gate.main([task_id])
    assert rc == 0, "a SECOND ledger-only commit must still not stale out the original verdict"

    # Now land a real source change — this must invalidate the (still
    # head-pinned-at-`head`) agentic_loop verdict, because the code it
    # certified is no longer what's at HEAD.
    (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
    source_commit = _commit_all(repo, "add real source change")
    assert source_commit != ledger_commit_2

    rc = gate.main([task_id])
    assert rc != 0, "a source commit after the verdict must stale it out"


def test_gate_never_writes_agentic_loop(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    before = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))["gates"]["agentic_loop"]
    gate.main([task_id])
    after = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))["gates"]["agentic_loop"]
    assert after == before == PENDING


def test_dry_run_always_exits_0_regardless_of_gate_state(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    rc = gate.main([task_id, "--dry-run"])
    assert rc == 0
