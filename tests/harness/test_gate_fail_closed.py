"""gate.py's `main()` must be fail-closed: it exits nonzero unless every
required gate — developer_loop, agentic_loop, browser_qa — is a GENUINE
pass, per the single shared definition in tools/harness/_gate_provenance
(also used by check.py, so the two tools cannot silently disagree). A
"genuine" pass requires every SCHEMA.yaml provenance field to be present
(not merely `status: pass` + `head_sha`), a fresh head_sha (current HEAD,
or reached only through task-ledger-only commits), and — for agentic_loop —
a reviewer distinct from the implementer with a diff_sha256 that still
matches a real recomputed `git diff`. `pending` and `skipped` are always
failures. agentic_loop is never written by gate.py (review.py owns it, see
test_review.py) — gate.py only reads whatever verdict is already on disk.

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

from tools.harness import gate, review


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


def _setup(tmp_path, monkeypatch, e2e: bool = True):
    """Build a real git repo with a tasks/ dir and (optionally) an e2e/
    dir, and patch gate.py (and review.py, so tests can seed a genuine
    verdict the same way a real reviewer would) to run inside it. Real
    dev-loop/browser commands are stubbed (fast, deterministic); real `git`
    plumbing always runs for real so provenance fields are genuine. Returns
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

    def _stub_run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
        # Real git plumbing must still run for real (gate.py's own
        # provenance computation depends on it); only the expensive dev-loop
        # / browser commands (pytest, mypy, npx playwright) are stubbed.
        # `env` (fix 11: run_browser_qa passes E2E_RUN_ID through it) is
        # accepted and ignored here — this stub never actually launches
        # Playwright.
        if cmd[0] == "git":
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
            return proc.returncode, proc.stdout + proc.stderr
        return 0, "ok"

    monkeypatch.setattr(gate, "REPO_ROOT", repo)
    monkeypatch.setattr(gate, "TASKS_DIR", tasks_dir)
    monkeypatch.setattr(gate, "_run", _stub_run)
    monkeypatch.setattr(review, "REPO_ROOT", repo)
    monkeypatch.setattr(review, "TASKS_DIR", tasks_dir)
    return repo, tasks_dir, task_id, head


def _seed_genuine_agentic_pass(repo: Path, task_id: str, base_sha: str, head_sha: str) -> None:
    """Record a real agentic_loop pass the same way an actual reviewer
    would: via review.write_verdict, so diff_sha256/tree_clean/reviewer/
    implementer are all genuine, not hand-forged. Leaves the ledger file
    uncommitted (as review.py always does) — caller commits it."""
    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="reviewer-agent",
        evidence="Read the diff; looks correct.",
        cwd=repo,
    )
    assert result.ok, result.message


def test_gate_exits_1_when_agentic_loop_is_pending(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    # agentic_loop is still the PENDING stub from _setup's initial commit.
    rc = gate.main([task_id])
    assert rc != 0


def test_gate_exits_1_when_browser_qa_is_skipped(tmp_path, monkeypatch):
    # No e2e/ dir -> browser_qa is recorded `skipped`, never `pass`, even
    # though agentic_loop is a genuine, fresh pass.
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch, e2e=False)
    _seed_genuine_agentic_pass(repo, task_id, head, head)
    _commit_all(repo, "record agentic_loop verdict")

    rc = gate.main([task_id])
    assert rc != 0


def test_gate_exits_1_when_agentic_loop_head_sha_is_stale(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    # Seed a genuine verdict pinned to `head`, commit it (ledger-only, so it
    # doesn't itself invalidate the verdict), then land a REAL source
    # commit afterward — the verdict's head_sha is no longer reachable
    # through ledger-only commits, so it must stop counting as a pass, even
    # though its status is `pass` and every other field is genuine.
    _seed_genuine_agentic_pass(repo, task_id, head, head)
    _commit_all(repo, "record agentic_loop verdict")
    (repo / "CHANGE.md").write_text("more work\n", encoding="utf-8")
    _commit_all(repo, "more work")

    rc = gate.main([task_id])
    assert rc != 0


def test_gate_exits_0_only_when_all_required_gates_pass_fresh(tmp_path, monkeypatch):
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    # agentic_loop recorded genuinely (real diff_sha256, tree_clean,
    # reviewer != implementer), pinned to `head` and committed ledger-only.
    _seed_genuine_agentic_pass(repo, task_id, head, head)
    ledger_commit = _commit_all(repo, "record agentic_loop verdict")

    # developer_loop/browser_qa are computed fresh by this same call (via
    # the stubbed _run returning 0 = pass) — their head_sha is set to
    # whatever `git rev-parse HEAD` returns right now (ledger_commit), and
    # the tree is clean at invocation time since we just committed.
    rc = gate.main([task_id])
    assert rc == 0

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    assert written["gates"]["developer_loop"]["status"] == "pass"
    assert written["gates"]["developer_loop"]["head_sha"] == ledger_commit
    assert written["gates"]["browser_qa"]["status"] == "pass"
    assert written["gates"]["browser_qa"]["head_sha"] == ledger_commit
    # gate.py must never have touched agentic_loop's recorded verdict.
    assert written["gates"]["agentic_loop"]["status"] == "pass"
    assert written["gates"]["agentic_loop"]["head_sha"] == head


def test_ledger_commit_does_not_self_invalidate_but_source_commit_does(tmp_path, monkeypatch):
    """The regression this test guards against: recording a verdict (or
    gate.py's own results) requires a commit, and that commit necessarily
    touches only `.harness/tasks/TASK-NNNN.yaml`. If freshness required
    byte-for-byte head_sha equality against current HEAD, THAT VERY COMMIT
    would immediately stale out the verdict it just recorded, and no
    committed state could ever pass gate.py — a permanently-red trap
    identical in shape to the tree_clean one, just displaced by one commit.
    Round trip: commit the ledger -> still exit 0. Commit a real source
    change on top -> now exit 1."""
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    _seed_genuine_agentic_pass(repo, task_id, head, head)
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


def test_forged_minimal_gate_block_is_rejected(tmp_path, monkeypatch):
    """F2: a hand-written `{status: pass, head_sha: HEAD}` block — no
    evidence, no command, no reviewer, no diff_sha256, no tree_clean — must
    NOT count as a pass. This is the exact forgery review.py was built to
    make expensive; gate.py must not accept it just because `status` and
    `head_sha` look right."""
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    forged = {"status": "pass", "head_sha": head}
    _write_task(tasks_dir, task_id, forged)
    _commit_all(repo, "hand-forge a minimal pass block")

    rc = gate.main([task_id])
    assert rc != 0


def test_forged_reviewer_equals_implementer_is_rejected(tmp_path, monkeypatch):
    """A gate block with every field present but reviewer == implementer
    must still be rejected — full provenance doesn't excuse self-review."""
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    forged = {
        "status": "pass",
        "base_sha": head,
        "head_sha": head,
        "tree_clean": True,
        "command": "review.py",
        "evidence": "self-approved",
        "evidence_digest": "x",
        "diff_sha256": "y",
        "reviewer": "implementer-agent",
        "implementer": "implementer-agent",
        "ran_at": "2026-01-01T00:00:00Z",
    }
    _write_task(tasks_dir, task_id, forged)
    _commit_all(repo, "hand-forge a self-reviewed pass block")

    rc = gate.main([task_id])
    assert rc != 0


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


def test_developer_loop_backend_commands_match_ci(tmp_path, monkeypatch):
    """R1: gate.py must run the same backend commands CI does, not a
    narrower `pytest -q` / `mypy src`. See BACKEND_DEV_LOOP_COMMANDS and
    test_developer_loop_ci_parity.py for the drift check against the
    workflow file itself; this asserts run_developer_loop actually issues
    those commands — bound to sys.executable (HAR-005, see
    test_gate_hermetic_binding.py), not the literal `python3` the constant
    is written with."""
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    seen: list[list[str]] = []

    def _record(cmd: list[str], cwd: Path) -> tuple[int, str]:
        seen.append(cmd)
        return 0, "ok"

    monkeypatch.setattr(gate, "_run", _record)
    gate.run_developer_loop(dry_run=False)

    assert [sys.executable, "-m", "pytest", "-q"] in seen
    assert [
        sys.executable,
        "-m",
        "mypy",
        "src",
        "tools/harness",
        "tools/controlplane",
        "tests",
    ] in seen


def test_developer_loop_fails_on_skipped_blocking_even_with_exit_code_zero(tmp_path, monkeypatch):
    """R1: pytest exits 0 when a test SKIPs, even a SKIPPED-BLOCKING one —
    exit code alone would read this as a pass. It must not be one: an
    untested infra claim is exactly the same defect shape as an unreviewed
    agentic_loop verdict, one door over."""
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)

    def _stub(cmd: list[str], cwd: Path) -> tuple[int, str]:
        if "pytest" in cmd:
            return 0, "10 infra test(s) skipped\nSKIPPED-BLOCKING: compose Postgres unavailable\n"
        return 0, "ok"

    monkeypatch.setattr(gate, "_run", _stub)
    result = gate.run_developer_loop(dry_run=False)

    assert result.status == "fail"
    assert "SKIPPED-BLOCKING" in result.evidence


def test_developer_loop_passes_when_no_skip_and_all_commands_succeed(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(gate, "_run", lambda cmd, cwd: (0, "131 passed"))
    result = gate.run_developer_loop(dry_run=False)
    assert result.status == "pass"


def test_developer_loop_records_infrastructure_unavailable_reason_code_for_skipped_blocking(
    tmp_path, monkeypatch
):
    """Fix 05 §5: `status` stays in the unchanged pass|fail|skipped|pending
    vocabulary (SKIPPED-BLOCKING still maps to `status: fail`), but
    `reason_code` is what actually distinguishes an infra-unreachable skip
    from a real product failure — #14 (`gate.py` folds everything into a
    single bool today)."""
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)

    def _stub(cmd: list[str], cwd: Path) -> tuple[int, str]:
        if "pytest" in cmd:
            return 0, "10 infra test(s) skipped\nSKIPPED-BLOCKING: compose Postgres unavailable\n"
        return 0, "ok"

    monkeypatch.setattr(gate, "_run", _stub)
    result = gate.run_developer_loop(dry_run=False)

    assert result.status == "fail"
    assert getattr(result, "reason_code", None) == "infrastructure_unavailable", (
        f"GateResult has no reason_code field, or it's not infrastructure_unavailable — got "
        f"{getattr(result, 'reason_code', '<missing>')!r}"
    )


def test_developer_loop_records_runner_unavailable_reason_code_for_a_missing_command(
    tmp_path, monkeypatch
):
    """A missing `npm`/`pytest` binary is a harness-execution problem, not
    a product failure — #14. Must not be indistinguishable from a real
    test failure in the reason code."""
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)

    def _stub(cmd: list[str], cwd: Path) -> tuple[int, str]:
        return 127, "command not found: npm"

    monkeypatch.setattr(gate, "_run", _stub)
    result = gate.run_developer_loop(dry_run=False)

    assert result.status == "fail"
    assert getattr(result, "reason_code", None) == "runner_unavailable", (
        f"expected reason_code=runner_unavailable, got {getattr(result, 'reason_code', '<missing>')!r}"
    )


def test_gate_records_tree_clean_true_despite_reviews_own_uncommitted_ledger_write(tmp_path, monkeypatch):
    """The sibling of the head_sha ancestry bug, found by running the whole
    mechanism end to end: review.py writes agentic_loop directly into the
    task's ledger file, uncommitted (by design — see review.py). If gate.py
    then runs, in the SAME session, WITHOUT that write having been
    committed first, `git status --porcelain` shows the ledger file as
    modified — and without the ignore_path exemption, gate.py would record
    `tree_clean: false` on developer_loop/browser_qa for evidence gathered
    against a tree that was clean of everything except the harness's own
    bookkeeping. Confirmed live against TASK-0002: both gates recorded
    tree_clean=false while `git status --porcelain` showed exactly one
    dirty file, the task's own ledger record.

    From a genuinely clean tree: record a real review verdict (uncommitted)
    -> run the full gate WITHOUT committing first -> every gate it writes
    must still record tree_clean: true."""
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{head}..{head}",
        reviewer="reviewer-agent",
        evidence="Read the diff; looks correct.",
        cwd=repo,
    )
    assert result.ok, result.message

    # Confirm the premise: the tree is dirty right now, and the ONLY dirt is
    # the task's own ledger record — review.py's write, not committed.
    porcelain = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    dirty_files = [line[3:].strip() for line in porcelain.splitlines() if line.strip()]
    assert dirty_files == [f".harness/tasks/{task_id}.yaml"]

    rc = gate.main([task_id])
    assert rc == 0, "gate.py must not fail-close on the harness's own uncommitted ledger write"

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    assert written["gates"]["developer_loop"]["tree_clean"] is True
    assert written["gates"]["browser_qa"]["tree_clean"] is True


def test_gate_still_reports_dirty_when_a_non_ledger_file_is_uncommitted(tmp_path, monkeypatch):
    """The other half of the property: the ignore_path exemption must be
    narrow. A real uncommitted change to anything other than this task's
    own ledger record is genuine dirt and must still make tree_clean False
    — and, since developer_loop/browser_qa's provenance would then be
    incomplete, must still fail-close the gate."""
    repo, tasks_dir, task_id, head = _setup(tmp_path, monkeypatch)
    (repo / "uncommitted_change.py").write_text("x = 1\n", encoding="utf-8")

    rc = gate.main([task_id])
    assert rc != 0

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    assert written["gates"]["developer_loop"]["tree_clean"] is False
    assert written["gates"]["browser_qa"]["tree_clean"] is False
