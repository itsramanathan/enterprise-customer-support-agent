"""Tests for tools/harness/check.py — the harness self-check (M1 in
docs/harness-fix-plan.md).

Most tests build a self-contained fixture `.harness` tree in `tmp_path`
(mirrors test_kickoff.py's approach) so they never touch the real ledger and
never depend on network, docker, or another agent's concurrent edits. A few
checks (status-gate entailment's head_sha freshness, stale-memory) need a
real git history to compare against, so those use a throwaway git repo
built in `tmp_path` too — never the real repo.

One test (`test_check_against_real_repo_matches_known_broken_set`) runs
check.py against the actual repo at HEAD and is the acceptance test named in
the U1 task brief: check.py must fail on exactly the known-broken set and
nothing else. It asserts the deterministic subset exactly and tolerates one
documented, currently-live exception — see that test's docstring.
"""

from __future__ import annotations

import shlex
import sys

import hashlib
import subprocess
from pathlib import Path

import pytest
import yaml

from tools.harness import check, kickoff
from tools.harness._store import REPO_ROOT


from tests.invariants._discovery import CANONICAL_CATEGORIES

# Fix 02: every "clean" fixture needs a full discovery_categories block or
# check_discovery_declaration reports discovery.category_undeclared for
# every missing key. All-absent is the simplest clean declaration for a
# fixture that doesn't otherwise care about discovery.
_ALL_CATEGORIES_ABSENT_DECLARATION = {
    "discovery_categories": {category: {"present": False} for category in CANONICAL_CATEGORIES}
}


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _init_git_repo(tmp_path: Path) -> Path:
    """A throwaway git repo under tmp_path, independent of the real repo,
    for tests that need a real HEAD sha / diff history."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("config", "user.email", "test@example.com", cwd=repo)
    _git("config", "user.name", "Test", cwd=repo)
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "seed", cwd=repo)
    return repo


SCHEMA_FIXTURE = {
    "vocabularies": {
        "status": [
            "proposed",
            "retrieved",
            "in-progress",
            "gated",
            "verified",
            "complete",
            "abandoned",
        ],
        "gate_status": ["pending", "pass", "fail", "skipped"],
        # Fix 16 (S3): the three vocabularies the real SCHEMA.yaml carries;
        # a fixture task declaring `tier: exempt` against a schema without
        # `vocabularies.tier` is (correctly) `discovery.vacuous`.
        "tier": ["exempt", "cosmetic", "light", "full"],
        "gate_scope": ["full", "localized"],
        "analysis_disposition_kind": ["predates"],
    }
}


def _gate(status: str = "pending", **overrides) -> dict:
    gate = {
        "status": status,
        "base_sha": None,
        "head_sha": None,
        "tree_clean": None,
        "command": None,
        "evidence": None,
        "evidence_digest": None,
        "reviewer": None,
        "implementer": None,
        "ran_at": None,
    }
    gate.update(overrides)
    return gate


def _make_harness(tmp_path: Path, *, tasks: list[dict] | None = None) -> Path:
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", SCHEMA_FIXTURE)
    for task in tasks or []:
        _write_yaml(harness_dir / "tasks" / f"{task['id']}.yaml", task)
    _write_yaml(
        harness_dir / "kickoff.yaml",
        {"project": "fixture", "phases": [{"id": 1, "name": "Phase 1", "status": "not-started"}]},
    )
    return harness_dir


# --- 1. schema conformance ---------------------------------------------------


def test_schema_conformance_flags_status_outside_vocab(tmp_path: Path) -> None:
    """TASK-0002's actual current defect: `status: done` is not in
    SCHEMA.yaml's enum."""
    task = {"id": "TASK-0002", "phase": 1, "status": "done", "gates": {}}
    findings = check.check_schema_conformance(SCHEMA_FIXTURE, [task])

    assert any(f.check_id == "schema.status" and f.record == "TASK-0002" for f in findings)
    assert all(f.blocking for f in findings)


def test_schema_conformance_flags_gate_status_outside_vocab(tmp_path: Path) -> None:
    task = {
        "id": "TASK-0009",
        "phase": 1,
        "status": "proposed",
        "gates": {"developer_loop": _gate(status="done")},
    }
    findings = check.check_schema_conformance(SCHEMA_FIXTURE, [task])

    assert any(f.check_id == "schema.gate_status" and "TASK-0009" in f.record for f in findings)


def test_schema_conformance_clean_task_produces_no_findings() -> None:
    task = {
        "id": "TASK-0010",
        "phase": 1,
        "status": "proposed",
        "gates": {"developer_loop": _gate(status="pending")},
    }
    assert check.check_schema_conformance(SCHEMA_FIXTURE, [task]) == []


def test_schema_conformance_flags_a_mapping_shaped_contracts_touched_element() -> None:
    """Fix 18-B: SCHEMA.yaml declares `contracts_touched` as a list of
    strings. An unquoted `- key: value` list item parses as a one-key
    mapping, not a string — the exact shape that crashed
    `retrieve.py reconcile` with `TypeError: cannot use
    'ruamel.yaml.comments.CommentedMap' as a set element`. check.py must
    catch this statically, not wait for reconcile to crash on it."""
    task = {
        "id": "TASK-0006",
        "phase": 2,
        "status": "gated",
        "gates": {},
        "contracts_touched": ["fine contract name", {"readiness endpoint payload": "additive"}],
    }
    findings = check.check_schema_conformance(SCHEMA_FIXTURE, [task])

    assert any(
        f.check_id == "schema.contracts_touched_shape" and f.record == "TASK-0006" for f in findings
    )
    assert all(f.blocking for f in findings)


def test_schema_conformance_silent_on_a_clean_list_of_string_contracts() -> None:
    task = {
        "id": "TASK-0011",
        "phase": 2,
        "status": "gated",
        "gates": {},
        "contracts_touched": ["contract a", "contract b"],
    }
    assert check.check_schema_conformance(SCHEMA_FIXTURE, [task]) == []


def test_schema_conformance_silent_when_contracts_touched_is_absent() -> None:
    task = {"id": "TASK-0012", "phase": 2, "status": "gated", "gates": {}}
    assert check.check_schema_conformance(SCHEMA_FIXTURE, [task]) == []


# --- 2. status-gate entailment ------------------------------------------------


def test_entailment_flags_hand_set_verified_over_pending_gate() -> None:
    """The sharper version of the `done` typo: every gate LOOKS like it
    could be fine, status says verified, but a required gate is still
    pending. Must exit 1 regardless of what the other gates say."""
    task = {
        "id": "TASK-0011",
        "status": "verified",
        "gates": {
            "developer_loop": _gate(status="pass", base_sha="a", head_sha="a", tree_clean=True,
                                     command="pytest", evidence="ok", evidence_digest="x", ran_at="t"),
            "agentic_loop": _gate(status="pending"),
            "browser_qa": _gate(status="pass", base_sha="a", head_sha="a", tree_clean=True,
                                 command="pw", evidence="ok", evidence_digest="x", ran_at="t"),
        },
    }
    findings = check.check_status_gate_entailment([task], current_head="a")

    assert any(
        f.check_id == "entailment.verified" and f.record == "TASK-0011.agentic_loop"
        for f in findings
    )


def test_entailment_flags_stale_head_sha() -> None:
    complete_gate = _gate(
        status="pass", base_sha="old", head_sha="old", tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    task = {
        "id": "TASK-0012",
        "status": "verified",
        "gates": {g: complete_gate for g in check.REQUIRED_GATES},
    }
    findings = check.check_status_gate_entailment([task], current_head="new")

    assert len(findings) == 3
    assert all("stale" in f.message for f in findings)


def test_entailment_passes_when_every_required_gate_is_provenance_complete_at_head(
    tmp_path: Path,
) -> None:
    """agentic_loop's rules (reviewer != implementer, a diff_sha256 that
    actually reproduces `git diff base_sha..head_sha`) come from U2's
    shared tools/harness/_gate_provenance module (gate_is_valid_pass) —
    see check_status_gate_entailment's docstring. diff_sha256 is
    load-bearing (recomputed, not merely stored), so this needs a REAL
    repo: base_sha == head_sha == the repo's own HEAD produces an empty
    diff, whose sha256 is a well-known constant."""
    repo = _init_git_repo(tmp_path)
    head = _git("rev-parse", "HEAD", cwd=repo)
    empty_diff_sha256 = hashlib.sha256(b"").hexdigest()

    developer_loop_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    agentic_loop_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="review.py", evidence="ok", evidence_digest="x", ran_at="t",
        reviewer="reviewer-agent", implementer="implementer-agent", diff_sha256=empty_diff_sha256,
    )
    task = {
        "id": "TASK-0013",
        "status": "verified",
        "gates": {
            "developer_loop": developer_loop_gate,
            "agentic_loop": agentic_loop_gate,
            "browser_qa": developer_loop_gate,
        },
    }
    assert check.check_status_gate_entailment([task], current_head=head, repo_root=repo) == []


def test_entailment_flags_agentic_loop_self_review(tmp_path: Path) -> None:
    """New behavior from adopting U2's shared _gate_provenance module:
    reviewer == implementer on agentic_loop is now caught here too, not
    just by gate.py/review.py — one implementation, imported twice."""
    repo = _init_git_repo(tmp_path)
    head = _git("rev-parse", "HEAD", cwd=repo)
    same_agent_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="review.py", evidence="ok", evidence_digest="x", ran_at="t",
        reviewer="same-agent", implementer="same-agent",
        diff_sha256=hashlib.sha256(b"").hexdigest(),
    )
    developer_loop_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    task = {
        "id": "TASK-0015",
        "status": "verified",
        "gates": {
            "developer_loop": developer_loop_gate,
            "agentic_loop": same_agent_gate,
            "browser_qa": developer_loop_gate,
        },
    }

    findings = check.check_status_gate_entailment([task], current_head=head, repo_root=repo)

    assert len(findings) == 1
    assert "self-review" in findings[0].message


def test_entailment_survives_a_ledger_only_commit_after_verification(tmp_path: Path) -> None:
    """The actual F2 regression U2's module exists to fix: the OLD
    byte-exact head_sha equality check meant a `verified` promotion
    self-destructed the moment ANYTHING was committed afterward — even the
    task-ledger commit that recorded the verification itself, which made
    `verified` practically unreachable and left every task settling at
    `gated` (exactly where a forged gate is invisible). A recorded
    head_sha that predates HEAD only through commits touching
    `.harness/tasks/TASK-NNNN.yaml` must still read as fresh."""
    repo = _init_git_repo(tmp_path)
    recorded_head = _git("rev-parse", "HEAD", cwd=repo)
    ledger_file = repo / ".harness" / "tasks" / "TASK-0099.yaml"
    ledger_file.parent.mkdir(parents=True)
    ledger_file.write_text("id: TASK-0099\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "record TASK-0099 gate results", cwd=repo)
    current_head = _git("rev-parse", "HEAD", cwd=repo)
    assert current_head != recorded_head

    complete_gate = _gate(
        status="pass", base_sha=recorded_head, head_sha=recorded_head, tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    agentic_gate = _gate(
        status="pass", base_sha=recorded_head, head_sha=recorded_head, tree_clean=True,
        command="review.py", evidence="ok", evidence_digest="x", ran_at="t",
        reviewer="reviewer-agent", implementer="implementer-agent",
        diff_sha256=hashlib.sha256(b"").hexdigest(),
    )
    task = {
        "id": "TASK-0099",
        "status": "verified",
        "gates": {"developer_loop": complete_gate, "agentic_loop": agentic_gate, "browser_qa": complete_gate},
    }

    assert check.check_status_gate_entailment([task], current_head=current_head, repo_root=repo) == []


def test_entailment_flags_stale_when_intervening_commit_touches_code(tmp_path: Path) -> None:
    """The ledger-only exemption is narrow on purpose: a commit that
    touches anything other than a TASK-NNNN.yaml ledger record (code,
    SCHEMA.yaml, a *.risk.yaml) must still invalidate the recorded
    head_sha — the evidence no longer describes what's on disk."""
    repo = _init_git_repo(tmp_path)
    recorded_head = _git("rev-parse", "HEAD", cwd=repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "change actual code", cwd=repo)
    current_head = _git("rev-parse", "HEAD", cwd=repo)

    complete_gate = _gate(
        status="pass", base_sha=recorded_head, head_sha=recorded_head, tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    task = {
        "id": "TASK-0098",
        "status": "verified",
        "gates": {"developer_loop": complete_gate, "agentic_loop": complete_gate, "browser_qa": complete_gate},
    }

    findings = check.check_status_gate_entailment([task], current_head=current_head, repo_root=repo)

    assert len(findings) == 3
    assert all("stale" in f.message for f in findings)


def test_entailment_ignores_non_verified_status() -> None:
    """`gated` is the honest intermediate state — not this check's job."""
    task = {"id": "TASK-0014", "status": "gated", "gates": {"developer_loop": _gate(status="pending")}}
    assert check.check_status_gate_entailment([task], current_head="a") == []


# --- `complete` entailment hole: complete is verified + reconciliation ------
#
# SCHEMA.yaml's entailment rule says `complete` requires everything
# `verified` requires (provenance-complete pass on every REQUIRED_GATE at
# current head) PLUS a `reconciliation` block. Before this fix,
# check_status_gate_entailment only matched status == "verified" exactly, so
# a task hand-set to `complete` with a failed/pending/stale required gate, or
# with no reconciliation block at all, produced zero findings — exactly what
# happened to TASK-0007 this session (browser_qa: fail, status hand-set to
# complete by a script, check.py exit 0).


def test_entailment_flags_complete_with_a_failed_required_gate() -> None:
    """(a) A `complete` task whose browser_qa gate is a `fail` must be
    caught the same way a `verified` task with a bad gate is — complete is
    a strictly stronger claim than verified, not an unrelated one."""
    passing_gate = _gate(
        status="pass", base_sha="a", head_sha="a", tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    task = {
        "id": "TASK-0007",
        "status": "complete",
        "gates": {
            "developer_loop": passing_gate,
            "agentic_loop": passing_gate,
            "browser_qa": _gate(status="fail"),
        },
        "reconciliation": {"actual_files": ["x.py"], "ran_at": "t"},
    }
    findings = check.check_status_gate_entailment([task], current_head="a")

    assert any(
        f.check_id == "entailment.complete" and f.record == "TASK-0007.browser_qa"
        for f in findings
    )
    assert all(f.blocking for f in findings)


def test_entailment_flags_complete_with_no_reconciliation_block(tmp_path: Path) -> None:
    """(b) A `complete` task with every required gate a genuine
    provenance-complete pass, but NO `reconciliation` block at all, must
    still be flagged — this is the actual TASK-0006 shape found in the real
    ledger while building this fix."""
    repo = _init_git_repo(tmp_path)
    head = _git("rev-parse", "HEAD", cwd=repo)
    developer_loop_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    agentic_loop_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="review.py", evidence="ok", evidence_digest="x", ran_at="t",
        reviewer="reviewer-agent", implementer="implementer-agent",
        diff_sha256=hashlib.sha256(b"").hexdigest(),
    )
    task = {
        "id": "TASK-0006",
        "status": "complete",
        "gates": {
            "developer_loop": developer_loop_gate,
            "agentic_loop": agentic_loop_gate,
            "browser_qa": developer_loop_gate,
        },
        # reconciliation key omitted entirely, as SCHEMA.yaml instructs
        # until reconciliation actually runs.
    }

    findings = check.check_status_gate_entailment([task], current_head=head, repo_root=repo)

    assert any(
        f.check_id == "entailment.complete_reconciliation" and f.record == "TASK-0006"
        for f in findings
    )


def test_entailment_complete_clean_when_gates_valid_and_reconciliation_present(
    tmp_path: Path,
) -> None:
    """(c) A `complete` task with provenance-complete gates AND a
    non-empty reconciliation block produces no finding."""
    repo = _init_git_repo(tmp_path)
    head = _git("rev-parse", "HEAD", cwd=repo)
    developer_loop_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    agentic_loop_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="review.py", evidence="ok", evidence_digest="x", ran_at="t",
        reviewer="reviewer-agent", implementer="implementer-agent",
        diff_sha256=hashlib.sha256(b"").hexdigest(),
    )
    task = {
        "id": "TASK-0016",
        "status": "complete",
        "gates": {
            "developer_loop": developer_loop_gate,
            "agentic_loop": agentic_loop_gate,
            "browser_qa": developer_loop_gate,
        },
        "reconciliation": {
            "predicted_files": ["a.py"],
            "actual_files": ["a.py"],
            "unpredicted": [],
            "ran_at": "t",
        },
    }

    assert check.check_status_gate_entailment([task], current_head=head, repo_root=repo) == []


def test_entailment_ignores_gated_task_with_a_failed_gate() -> None:
    """(d) `gated` stays the honest intermediate state even when a required
    gate has failed outright — still not this check's job."""
    task = {
        "id": "TASK-0017",
        "status": "gated",
        "gates": {
            "developer_loop": _gate(status="pass"),
            "agentic_loop": _gate(status="pass"),
            "browser_qa": _gate(status="fail"),
        },
    }
    assert check.check_status_gate_entailment([task], current_head="a") == []


# --- gate.unprovenanced_pass: the complementary check, any status --------------


def test_gate_unprovenanced_pass_flags_a_bare_pass_on_a_gated_task() -> None:
    """CRITICAL regression test, encoding the real incident directly: a
    `gated` task (NOT verified — check_status_gate_entailment above
    deliberately doesn't look at it) with a gate that's just
    `{status: pass}` and nothing else must produce a finding. Before this
    check existed, it produced none — TASK-0001 and TASK-0002 each carry
    six such gates in the live ledger right now, and check.py reported 0
    findings for all of them."""
    task = {
        "id": "TASK-0020",
        "status": "gated",
        "gates": {"developer_loop": {"status": "pass"}},
    }

    findings = check.check_gate_unprovenanced_pass([task], current_head="a")

    assert len(findings) == 1
    assert findings[0].check_id == "gate.unprovenanced_pass"
    assert findings[0].record == "TASK-0020.developer_loop"
    assert "missing provenance field" in findings[0].message


def test_gate_unprovenanced_pass_checks_every_task_status_not_just_gated() -> None:
    """Deliberately status-agnostic — a bare pass is the same lie whether
    the task is proposed, in-progress, gated, or complete."""
    task = {
        "id": "TASK-0021",
        "status": "in-progress",
        "gates": {"browser_qa": {"status": "pass"}},
    }
    findings = check.check_gate_unprovenanced_pass([task], current_head="a")
    assert len(findings) == 1


def test_gate_unprovenanced_pass_silent_on_a_provenance_complete_pass(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    head = _git("rev-parse", "HEAD", cwd=repo)
    complete_gate = _gate(
        status="pass", base_sha=head, head_sha=head, tree_clean=True,
        command="pytest", evidence="ok", evidence_digest="x", ran_at="t",
    )
    task = {"id": "TASK-0022", "status": "gated", "gates": {"developer_loop": complete_gate}}

    assert check.check_gate_unprovenanced_pass([task], current_head=head, repo_root=repo) == []


def test_gate_unprovenanced_pass_silent_on_a_non_pass_gate() -> None:
    """A pending/fail/skipped gate isn't claiming anything false — only a
    declared `pass` is a claim this check verifies."""
    task = {"id": "TASK-0023", "status": "gated", "gates": {"developer_loop": {"status": "pending"}}}
    assert check.check_gate_unprovenanced_pass([task], current_head="a") == []


def test_gate_unprovenanced_pass_is_distinct_from_entailment_verified() -> None:
    """A `verified` task with a bad gate raises BOTH findings — they're
    different claims (the task's declared status overclaims vs. this
    specific gate record asserts a pass nothing backs) that both happen to
    be true here, not duplicates of each other."""
    task = {"id": "TASK-0024", "status": "verified", "gates": {"developer_loop": {"status": "pass"}}}

    entailment_findings = check.check_status_gate_entailment([task], current_head="a")
    unprovenanced_findings = check.check_gate_unprovenanced_pass([task], current_head="a")

    assert any(
        f.check_id == "entailment.verified" and f.record == "TASK-0024.developer_loop"
        for f in entailment_findings
    )
    assert len(unprovenanced_findings) == 1
    assert unprovenanced_findings[0].check_id == "gate.unprovenanced_pass"
    assert unprovenanced_findings[0].record == "TASK-0024.developer_loop"


# --- 3. proof liveness --------------------------------------------------------


def _active_invariant(iid: str, path: str, command: str, **overrides) -> dict:
    inv = {
        "id": iid,
        "statement": "A scoped statement about one file.",
        "severity": "high",
        "state": "ACTIVE",
        "proof_status": "passing",
        "proof": {"path": path, "command": command},
    }
    inv.update(overrides)
    return inv


def test_proof_liveness_flags_dead_path(tmp_path: Path) -> None:
    """The INV-SEC-0001 specimen: proof.path points at a file that no
    longer exists."""
    inv = _active_invariant("INV-TEST-0001", "does/not/exist.py", "pytest does/not/exist.py")
    harness_dir = tmp_path / ".harness"

    findings = check.check_proof_liveness(harness_dir, [inv], current_head="a", write=False, repo_root=tmp_path)

    assert findings == [
        check.Finding(True, "proof.dead_path", "INV-TEST-0001", "proof.path 'does/not/exist.py' does not exist")
    ]


def test_proof_liveness_flags_zero_collected_tests(tmp_path: Path) -> None:
    """Fix 05: run_proof dispatches purely on the proof's PATH, not on the
    recorded `command` string — a `-k` filter in `command` (the old way
    this test forced 0 collected) is no longer consulted at all. Force zero
    collection the only way that still works post-fix-05: the file itself
    has no `test_*` functions."""
    test_file = tmp_path / "tests" / "test_empty.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def helper_not_a_test(): pass\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0002", "tests/test_empty.py", "pytest -q tests/test_empty.py")

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert len(findings) == 1
    assert findings[0].check_id == "proof.broken"
    # pytest --collect-only exits nonzero (rc=5, "no tests collected") on a
    # file with zero test functions, which run_proof treats as this file's
    # own import/collection problem, not merely "collected 0" — see
    # _proof_runner._run_pytest's rc!=0-and-collected==0 branch.
    assert "proof_import_failed" in findings[0].message


def test_proof_liveness_flags_a_failing_proof(tmp_path: Path) -> None:
    test_file = tmp_path / "tests" / "test_failing.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_always_fails():\n    assert False\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0003", "tests/test_failing.py", "pytest -q tests/test_failing.py")

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert len(findings) == 1
    assert findings[0].check_id == "proof.broken"
    assert "proof_failed" in findings[0].message


def test_proof_liveness_classifies_a_failing_pytest_proof_as_broken_not_not_reproducible(
    tmp_path: Path,
) -> None:
    """Team-lead's directive: proof_kind unit/api/static failures stay
    `proof.broken` — only browser/infra run failures get the
    NOT-REPRODUCIBLE classification, since a unit test's pass/fail is a
    property of the code, not of shared external state."""
    test_file = tmp_path / "tests" / "test_failing.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_always_fails():\n    assert False\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0003b", "tests/test_failing.py", "pytest -q tests/test_failing.py")

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert findings[0].check_id == "proof.broken"


def test_proof_liveness_classifies_an_infrastructure_unavailable_browser_proof_as_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 05 (docs/harness-fixes/05-proof-runner-outcomes.md §5) replaces
    the old proof_kind-based NOT-REPRODUCIBLE heuristic with an
    outcome-based one: run_proof no longer takes a `command` to swap in a
    stub for (it dispatches purely on the proof's path and builds its own
    npx playwright invocation — see _proof_runner._run_browser), so this
    test monkeypatches run_proof itself to return the canned
    infrastructure_unavailable BLOCKED outcome the real INV-QA-0001 case
    (a shared DB fixture / live UI state that can go down independently of
    the proof's own correctness) is modeled on."""
    from tools.harness._proof_runner import Outcome, ProofRun, ReasonCode

    proof_file = tmp_path / "spec.ts"
    proof_file.write_text("// fixture\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0007b", "spec.ts", "npx playwright test spec.ts", proof_kind="browser")

    monkeypatch.setattr(
        check,
        "run_proof",
        lambda *a, **kw: ProofRun(
            outcome=Outcome.BLOCKED,
            reason=ReasonCode.infrastructure_unavailable,
            runner="browser",
            target="spec.ts",
            collected=1,
            passed=None,
            skipped=None,
            output_tail="",
            detail="SKIPPED-BLOCKING: an infra claim went unproven, not a product failure",
        ),
    )

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert len(findings) == 1
    assert findings[0].check_id == "proof.blocked"


def test_proof_liveness_classifies_a_zero_collected_browser_proof_as_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Collecting zero tests is a structural property of the proof itself
    (ERROR/proof_not_collected), not environment-dependent (BLOCKED) —
    stays `proof.broken` even for a browser-kind proof. See the comment on
    the sibling BLOCKED test above for why this monkeypatches run_proof
    rather than swapping in a stub command."""
    from tools.harness._proof_runner import Outcome, ProofRun, ReasonCode

    proof_file = tmp_path / "spec.ts"
    proof_file.write_text("// fixture\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0007c", "spec.ts", "npx playwright test spec.ts", proof_kind="browser")

    monkeypatch.setattr(
        check,
        "run_proof",
        lambda *a, **kw: ProofRun(
            outcome=Outcome.ERROR,
            reason=ReasonCode.proof_not_collected,
            runner="browser",
            target="spec.ts",
            collected=0,
            passed=None,
            skipped=None,
            output_tail="",
            detail="target collected 0 tests",
        ),
    )

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert len(findings) == 1
    assert findings[0].check_id == "proof.broken"
    assert "proof_not_collected" in findings[0].message


def test_proof_liveness_passes_for_a_real_passing_proof(tmp_path: Path) -> None:
    test_file = tmp_path / "tests" / "test_passing.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_always_passes():\n    assert True\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0004", "tests/test_passing.py", "pytest -q tests/test_passing.py")

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert findings == []


def test_static_proof_kind_actually_executes_and_catches_a_failure(tmp_path: Path) -> None:
    """CRITICAL regression test, encoding the adversarial-review incident
    directly: proof_kind: static used to short-circuit to a path-exists-
    only check ("no runtime to collect/run") and restamp `passing` under
    --write, with the real proof.command NEVER RUN. Team-lead's decisive
    experiment: neuter every assert in the real proof for a critical
    invariant to `pass` and run check.py — exit 0, 0 findings, 0.12s, for
    all three ACTIVE invariants (every one was `proof_kind: static`). The
    premise was simply wrong: these "static" proofs are pytest tests
    (static describes what they ANALYSE — source, not a running system —
    not that they need no execution). This test proves the fix: a
    proof_kind: static invariant pointing at a REAL, currently-failing
    pytest test must be caught as proof.broken, not silently reported
    passing."""
    test_file = tmp_path / "tests" / "test_neutered.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_should_fail():\n    assert False\n", encoding="utf-8")
    inv = _active_invariant(
        "INV-SEC-0001",
        "tests/test_neutered.py",
        "pytest -q tests/test_neutered.py",
        proof_kind="static",
        severity="critical",
    )

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert len(findings) == 1
    assert findings[0].check_id == "proof.broken"


def test_static_proof_kind_actually_executes_and_stays_clean_when_it_genuinely_passes(
    tmp_path: Path,
) -> None:
    """The other half of the same regression test: a proof_kind: static
    invariant pointing at a REAL, currently-passing pytest test must still
    report clean — the fix makes static proofs execute, it does not make
    them fail unconditionally."""
    test_file = tmp_path / "tests" / "test_real.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_should_pass():\n    assert True\n", encoding="utf-8")
    inv = _active_invariant(
        "INV-SEC-0001", "tests/test_real.py", "pytest -q tests/test_real.py", proof_kind="static"
    )

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert findings == []


def test_proof_liveness_flags_skipped_tests_as_broken_not_passing(tmp_path: Path) -> None:
    """A second, related finding from the review: pytest/playwright exit 0
    on an all-skipped run, and the old dispatch code only checked the exit
    code — so a proof whose test was skipped (deliberately or by
    accident) was reported `passing`, having verified nothing."""
    test_file = tmp_path / "tests" / "test_skipped.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        "import pytest\n\n@pytest.mark.skip(reason='demo')\ndef test_x():\n    assert False\n",
        encoding="utf-8",
    )
    inv = _active_invariant("INV-TEST-0060", "tests/test_skipped.py", "pytest -q tests/test_skipped.py")

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert len(findings) == 1
    assert findings[0].check_id == "proof.broken"
    assert "skipped" in findings[0].message


def test_execution_non_vacuous_finding_fires_when_active_but_nothing_ran_and_no_explanation() -> None:
    """Unit test for the aggregate execution non-vacuity assertion,
    extracted as a pure function specifically so it's testable without
    needing to reproduce (or re-break) the whole collect+run loop. This is
    the direct guard against a FUTURE version of the "static" bug: some
    new branch silently short-circuits execution while returning as if it
    had checked something, and there's no per-record finding explaining
    why."""
    finding = check._execution_non_vacuous_finding(3, 0, other_findings_present=False)
    assert finding is not None
    assert finding.check_id == "discovery.vacuous"
    assert finding.record == "proof_liveness.execution"


def test_execution_non_vacuous_finding_silent_when_other_findings_explain_it() -> None:
    """A dead_path or skipped_blocking finding already explains why
    nothing ran for that record — the aggregate check must not duplicate
    that explanation."""
    assert check._execution_non_vacuous_finding(1, 0, other_findings_present=True) is None


def test_execution_non_vacuous_finding_silent_when_something_executed() -> None:
    assert check._execution_non_vacuous_finding(3, 2, other_findings_present=False) is None


def test_execution_non_vacuous_finding_silent_when_no_active_invariants() -> None:
    assert check._execution_non_vacuous_finding(0, 0, other_findings_present=False) is None


def test_proof_liveness_ignores_non_active_invariants(tmp_path: Path) -> None:
    inv = _active_invariant("INV-TEST-0005", "does/not/exist.py", "pytest x", state="SUPERSEDED")
    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)
    assert findings == []


def test_proof_liveness_reports_skipped_blocking_for_unavailable_infra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof_file = tmp_path / "tests" / "test_infra.py"
    proof_file.parent.mkdir(parents=True)
    proof_file.write_text("def test_x(): pass\n", encoding="utf-8")
    inv = _active_invariant(
        "INV-TEST-0006", "tests/test_infra.py", "pytest tests/test_infra.py", proof_kind="infra"
    )
    monkeypatch.setattr(check, "_infra_available", lambda repo_root: False)

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert len(findings) == 1
    assert findings[0].check_id == "proof.skipped_blocking"
    assert "SKIPPED-BLOCKING" in findings[0].message


def test_proof_liveness_dispatches_browser_proof_kind_via_a_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercises the browser-proof-passes path through check_proof_liveness.

    Fix 05: run_proof no longer reads `command` at all — it always builds a
    real `npx playwright` invocation from the proof's path
    (_proof_runner._run_browser), so a stub script substituted in for
    `command` can no longer intercept it. This monkeypatches run_proof
    itself with a canned PASS result instead; INV-QA-0001's real dispatch
    (a genuine `npx playwright test` against the live compose stack) is
    exercised by the real-repo test below."""
    from tools.harness._proof_runner import Outcome, ProofRun, ReasonCode

    proof_file = tmp_path / "spec.ts"
    proof_file.write_text("// fixture\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0007", "spec.ts", "npx playwright test spec.ts", proof_kind="browser")

    monkeypatch.setattr(
        check,
        "run_proof",
        lambda *a, **kw: ProofRun(
            outcome=Outcome.PASS,
            reason=ReasonCode.proof_passed,
            runner="browser",
            target="spec.ts",
            collected=1,
            passed=1,
            skipped=0,
            output_tail="",
            detail="passed",
        ),
    )

    findings = check.check_proof_liveness(tmp_path / ".harness", [inv], current_head="a", write=False, repo_root=tmp_path)

    assert findings == []


def test_write_mode_stamps_last_verified_sha_on_success(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    test_file = tmp_path / "tests" / "test_passing.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_ok(): assert True\n", encoding="utf-8")
    inv_id = "INV-TEST-0008"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        _active_invariant(inv_id, "tests/test_passing.py", "pytest -q tests/test_passing.py"),
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]

    findings = check.check_proof_liveness(harness_dir, invariants, current_head="deadbeef", write=True, repo_root=tmp_path)

    assert findings == []
    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["last_verified_sha"] == "deadbeef"


def test_write_mode_marks_proof_status_broken_on_failure(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    inv_id = "INV-TEST-0009"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        _active_invariant(inv_id, "does/not/exist.py", "pytest does/not/exist.py"),
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]

    check.check_proof_liveness(harness_dir, invariants, current_head="a", write=True, repo_root=tmp_path)

    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["proof_status"] == "broken"


def test_write_mode_restamps_passing_once_a_broken_unit_proof_is_fixed(tmp_path: Path) -> None:
    """proof_status must not be a one-way latch (U7's finding): a proof
    that was `broken` and is now fixed must self-clear back to `passing`
    under --write, not stay stuck until a human hand-edits the record."""
    harness_dir = tmp_path / ".harness"
    test_file = tmp_path / "tests" / "test_fixable.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_fails(): assert False\n", encoding="utf-8")
    inv_id = "INV-TEST-0010"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        _active_invariant(inv_id, "tests/test_fixable.py", "pytest -q tests/test_fixable.py", proof_status="broken"),
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]
    check.check_proof_liveness(harness_dir, invariants, current_head="a", write=True, repo_root=tmp_path)
    assert check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")["proof_status"] == "broken"

    # The proof gets fixed — no code changes here, just the underlying test.
    test_file.write_text("def test_fails(): assert True\n", encoding="utf-8")
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]
    findings = check.check_proof_liveness(harness_dir, invariants, current_head="b", write=True, repo_root=tmp_path)

    assert findings == []
    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["proof_status"] == "passing"
    assert on_disk["last_verified_sha"] == "b"


def test_write_mode_does_not_auto_clear_a_browser_proof_on_a_single_green_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Team-lead's caution: a browser/infra proof depends on external
    mutable state (INV-QA-0001 passed on one run and failed on the next
    with no code change). A single successful run must not restamp
    `passing` for these kinds — only last_verified_sha advances; clearing
    proof_status is left to a human or to the underlying flakiness
    actually getting fixed (U8).

    Fix 05: run_proof no longer reads `command`, so this monkeypatches it
    with a canned PASS result rather than a stub script — see the sibling
    dispatch test above for why."""
    from tools.harness._proof_runner import Outcome, ProofRun, ReasonCode

    harness_dir = tmp_path / ".harness"
    proof_file = tmp_path / "spec.ts"
    proof_file.write_text("// fixture\n", encoding="utf-8")
    inv_id = "INV-TEST-0011"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        _active_invariant(
            inv_id, "spec.ts", "npx playwright test spec.ts", proof_kind="browser", proof_status="broken"
        ),
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]

    monkeypatch.setattr(
        check,
        "run_proof",
        lambda *a, **kw: ProofRun(
            outcome=Outcome.PASS,
            reason=ReasonCode.proof_passed,
            runner="browser",
            target="spec.ts",
            collected=1,
            passed=1,
            skipped=0,
            output_tail="",
            detail="passed",
        ),
    )

    findings = check.check_proof_liveness(harness_dir, invariants, current_head="c", write=True, repo_root=tmp_path)

    assert findings == []
    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["proof_status"] == "broken"  # NOT auto-cleared
    assert on_disk["last_verified_sha"] == "c"  # this run's success still recorded


# --- 4. quantification mismatch -----------------------------------------------


def test_quantification_mismatch_flags_universal_statement_with_per_instance_scope() -> None:
    inv = {
        "id": "INV-TEST-0020",
        "statement": "Every session token must be signed and verified server-side.",
        "quantification": "per-instance",
    }
    findings = check.check_quantification_mismatch([inv])
    assert len(findings) == 1
    assert findings[0].check_id == "quantification.mismatch"


def test_quantification_no_flag_when_scope_is_universal() -> None:
    inv = {
        "id": "INV-TEST-0021",
        "statement": "Every migration revision on disk must be pinned.",
        "quantification": "universal",
    }
    assert check.check_quantification_mismatch([inv]) == []


def test_quantification_no_flag_when_field_absent() -> None:
    """Backfill hasn't happened yet on most records — absence is not
    itself a failure (see .harness/learned/README.md)."""
    inv = {"id": "INV-TEST-0022", "statement": "Every route must be scoped."}
    assert check.check_quantification_mismatch([inv]) == []


def test_quantification_mismatch_never_offers_narrowing_for_a_critical_invariant() -> None:
    """The incident this test encodes: U7 read the old message (which
    listed narrowing before strengthening) and narrowed INV-SEC-0001's
    critical statement into a description of what one module does,
    explicitly noting it was "not proven as a system-wide property." A
    tool's own remediation text is not neutral — the remedy listed first
    is the remedy people take. For severity: critical, narrowing must not
    be on the menu at all."""
    inv = {
        "id": "INV-SEC-0001",
        "statement": "Session tokens must be signed and verified server-side.",
        "quantification": "per-instance",
        "severity": "critical",
    }
    findings = check.check_quantification_mismatch([inv])

    assert len(findings) == 1
    message = findings[0].message
    assert "Do NOT narrow" in message
    assert "universal proof" in message
    assert "narrow the statement's wording" not in message  # the old, dangerous phrasing


def test_quantification_mismatch_lists_strengthening_first_for_non_critical() -> None:
    inv = {
        "id": "INV-TEST-0023",
        "statement": "Every route must be scoped.",
        "quantification": "per-instance",
        "severity": "high",
    }
    findings = check.check_quantification_mismatch([inv])

    message = findings[0].message
    strengthen_pos = message.find("strengthen")
    narrow_pos = message.find("narrow")
    assert strengthen_pos != -1
    assert narrow_pos == -1 or strengthen_pos < narrow_pos
    assert "genuinely overclaims" in message
    assert "say so explicitly in the commit" in message


# --- 5. evals/README.yaml drift -----------------------------------------------


def test_evals_drift_flags_location_and_status_mismatch(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_yaml(
        harness_dir / "learned" / "evals" / "README.yaml",
        {
            "evals": [
                {
                    "invariant": "INV-TEST-0030",
                    "proves": "Some claim.",
                    "location": "old/dead/path.ts",
                    "status": "pending",
                }
            ]
        },
    )
    inv = {
        "id": "INV-TEST-0030",
        "statement": "Some claim.",
        "proof": {"path": "real/current/path.ts"},
        "proof_status": "passing",
    }

    findings = check.check_evals_drift(harness_dir, [inv])

    assert len(findings) == 1
    assert findings[0].check_id == "evals.drift"
    assert "old/dead/path.ts" in findings[0].message
    assert "real/current/path.ts" in findings[0].message


def test_evals_drift_flags_missing_entry(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "learned" / "evals" / "README.yaml", {"evals": []})
    inv = {"id": "INV-TEST-0031", "statement": "x", "proof": {"path": "p"}, "proof_status": "passing"}

    findings = check.check_evals_drift(harness_dir, [inv])

    assert findings == [
        check.Finding(True, "evals.drift", "INV-TEST-0031", "invariant has no evals/README.yaml entry")
    ]


def test_evals_drift_clean_when_generated_view_matches(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_yaml(
        harness_dir / "learned" / "evals" / "README.yaml",
        {"evals": [{"invariant": "INV-TEST-0032", "proves": "x", "location": "p.py", "status": "passing"}]},
    )
    inv = {"id": "INV-TEST-0032", "statement": "x", "proof": {"path": "p.py"}, "proof_status": "passing"}

    assert check.check_evals_drift(harness_dir, [inv]) == []


def test_emit_evals_readme_round_trips_with_check_evals_drift(tmp_path: Path) -> None:
    """check.py must be able to EMIT the file it validates (see the M1
    docstring) — regenerating from a drifted state must produce a file that
    then reads as clean."""
    harness_dir = tmp_path / ".harness"
    _write_yaml(
        harness_dir / "learned" / "evals" / "README.yaml",
        {"evals": [{"invariant": "INV-TEST-0033", "proves": "x", "location": "stale.py", "status": "pending"}]},
    )
    inv = {"id": "INV-TEST-0033", "statement": "x", "proof": {"path": "real.py"}, "proof_status": "passing"}

    check.emit_evals_readme(harness_dir, [inv])

    assert check.check_evals_drift(harness_dir, [inv]) == []


# --- 6. stale memory -----------------------------------------------------------


def test_stale_memory_flags_a_changed_proof_file(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    old_sha = _git("rev-parse", "HEAD", cwd=repo)
    proof_file = repo / "proof.py"
    proof_file.write_text("v1\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "add proof", cwd=repo)
    proof_file.write_text("v2\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "change proof", cwd=repo)

    inv = {"id": "INV-TEST-0040", "last_verified_sha": old_sha, "proof": {"path": "proof.py"}}
    findings = check.check_stale_memory([inv], repo_root=repo)

    assert len(findings) == 1
    assert findings[0].check_id == "memory.stale"
    assert findings[0].blocking is False  # informational, consumed by retrieval later


def test_stale_memory_silent_when_proof_file_unchanged(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    current_sha = _git("rev-parse", "HEAD", cwd=repo)
    inv = {"id": "INV-TEST-0041", "last_verified_sha": current_sha, "proof": {"path": "README.md"}}
    assert check.check_stale_memory([inv], repo_root=repo) == []


def test_stale_memory_skips_records_with_no_last_verified_sha() -> None:
    inv = {"id": "INV-TEST-0042", "proof": {"path": "x.py"}}
    assert check.check_stale_memory([inv], repo_root=REPO_ROOT) == []


def test_stale_memory_flags_a_forged_or_garbage_last_verified_sha(tmp_path: Path) -> None:
    """MEDIUM finding from the adversarial review: `git diff <bad-sha>
    HEAD` exits nonzero for a sha that doesn't resolve (forged, hand-
    typed, or garbage). The original code only branched on "confirmed
    changed" vs. everything else, so an unresolvable sha silently fell
    into "not stale" — and after the auto-clear fix, would have actively
    CLEARED `stale` on input that was never actually verified. This must
    be its own loud, blocking finding instead."""
    repo = _init_git_repo(tmp_path)
    inv = {"id": "INV-TEST-0047", "last_verified_sha": "not-a-real-sha-0000000", "proof": {"path": "README.md"}}

    findings = check.check_stale_memory([inv], repo_root=repo)

    assert findings == [
        check.Finding(
            True,
            "memory.unverifiable_sha",
            "INV-TEST-0047",
            "last_verified_sha='not-a-real-sha-0000000' does not resolve in this repo "
            "(git diff exit 128) — cannot confirm currency, not treating unresolvable "
            "input as either stale or current",
        )
    ]


def test_stale_memory_does_not_auto_clear_stale_on_a_forged_sha(tmp_path: Path) -> None:
    """The dangerous direction specifically: a record already flagged
    `stale: true` must NOT be cleared just because the (forged) sha fails
    to resolve — that would be worse than the original bug, since it
    actively asserts currency for something never checked."""
    repo = _init_git_repo(tmp_path)
    harness_dir = tmp_path / ".harness"
    inv_id = "INV-TEST-0048"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        {
            "id": inv_id,
            "last_verified_sha": "not-a-real-sha-0000000",
            "proof": {"path": "README.md"},
            "stale": True,
            "stale_reason": "some earlier drift",
        },
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]

    check.check_stale_memory(invariants, repo_root=repo, harness_dir=harness_dir, write=True)

    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["stale"] is True  # NOT cleared on unverifiable input


def test_stale_memory_write_mode_persists_stale_flag_for_retrieve_py(tmp_path: Path) -> None:
    """retrieve.py (U4) withholds a record on ANY of `stale: true`,
    `proof_status: broken`, or `state: STALE` — this check writes the
    first, under --write, so U4's contract is satisfied with no further
    coordination."""
    repo = _init_git_repo(tmp_path)
    old_sha = _git("rev-parse", "HEAD", cwd=repo)
    proof_file = repo / "proof.py"
    proof_file.write_text("v1\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "add proof", cwd=repo)
    proof_file.write_text("v2\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "change proof", cwd=repo)

    harness_dir = tmp_path / ".harness"
    inv_id = "INV-TEST-0043"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        {"id": inv_id, "last_verified_sha": old_sha, "proof": {"path": "proof.py"}},
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]

    check.check_stale_memory(invariants, repo_root=repo, harness_dir=harness_dir, write=True)

    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["stale"] is True
    assert "proof.py" in on_disk["stale_reason"]


def test_stale_memory_clears_stale_flag_once_the_record_is_current_again(tmp_path: Path) -> None:
    """One-way latch fix (U7's finding, repointing INV-SEC-0001): a record
    hand-cleared by a human because the mechanism never wrote `stale:
    false` back is the tell that the mechanism is incomplete. Once
    last_verified_sha is advanced past the proof file's last change,
    `stale`/`stale_reason` must self-clear under --write."""
    repo = _init_git_repo(tmp_path)
    proof_file = repo / "proof.py"
    proof_file.write_text("v1\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "add proof", cwd=repo)
    old_sha = _git("rev-parse", "HEAD", cwd=repo)
    proof_file.write_text("v2\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "change proof", cwd=repo)
    new_sha = _git("rev-parse", "HEAD", cwd=repo)

    harness_dir = tmp_path / ".harness"
    inv_id = "INV-TEST-0044"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        {
            "id": inv_id,
            "last_verified_sha": old_sha,
            "proof": {"path": "proof.py"},
            "stale": True,
            "stale_reason": "some earlier drift",
        },
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]
    check.check_stale_memory(invariants, repo_root=repo, harness_dir=harness_dir, write=True)
    assert check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")["stale"] is True

    # Re-verified: last_verified_sha now postdates the file's last change.
    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    on_disk["last_verified_sha"] = new_sha
    _write_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml", on_disk)
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]

    findings = check.check_stale_memory(invariants, repo_root=repo, harness_dir=harness_dir, write=True)

    assert findings == []
    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["stale"] is False
    assert on_disk["stale_reason"] is None


def test_stale_memory_does_not_auto_clear_a_flapping_browser_proof(tmp_path: Path) -> None:
    """The browser/infra caution mirrored from proof_status: the proof
    file being unchanged is not evidence a browser/infra proof is
    trustworthy (it can flap with no code change — see INV-QA-0001).
    `stale` only auto-clears for these kinds when proof_status also
    currently reads `passing`."""
    repo = _init_git_repo(tmp_path)
    proof_file = repo / "spec.ts"
    proof_file.write_text("v1\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "add spec", cwd=repo)
    current_sha = _git("rev-parse", "HEAD", cwd=repo)

    harness_dir = tmp_path / ".harness"
    inv_id = "INV-TEST-0045"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        {
            "id": inv_id,
            "last_verified_sha": current_sha,
            "proof": {"path": "spec.ts"},
            "proof_kind": "browser",
            "proof_status": "broken",  # still flapping, not currently passing
            "stale": True,
            "stale_reason": "some earlier drift",
        },
    )
    invariants = [check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")]

    findings = check.check_stale_memory(invariants, repo_root=repo, harness_dir=harness_dir, write=True)

    assert findings == []  # file itself hasn't changed, so no new stale finding
    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["stale"] is True  # NOT auto-cleared — proof_status isn't "passing"


def test_run_all_reloads_invariants_between_proof_liveness_and_later_checks(tmp_path: Path) -> None:
    """Ordering artifact (team-lead finding): within a single --write
    pass, check_stale_memory used to run against the PRE-restamp
    last_verified_sha loaded before check_proof_liveness wrote its update,
    so a record fixed earlier in the same pass could be misreported stale
    by a later step in that same pass. This is the end-to-end proof that
    run_all() reloads between them."""
    repo = _init_git_repo(tmp_path)
    test_file = repo / "test_ok.py"
    test_file.write_text("def test_ok(): assert True\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "add test", cwd=repo)
    initial_sha = _git("rev-parse", "HEAD", cwd=repo)
    test_file.write_text("def test_ok(): assert True  # touched\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "touch test", cwd=repo)
    current_head = _git("rev-parse", "HEAD", cwd=repo)

    harness_dir = repo / ".harness"
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", SCHEMA_FIXTURE)
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": []})
    inv_id = "INV-TEST-0046"
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        {
            "id": inv_id,
            "statement": "A scoped statement.",
            "severity": "high",
            "state": "ACTIVE",
            "proof_status": "broken",
            "last_verified_sha": initial_sha,  # predates the touch commit -> stale
            "proof": {"path": "test_ok.py", "command": "pytest -q test_ok.py"},
        },
    )
    _write_yaml(harness_dir / "learned" / "evals" / "README.yaml", {"evals": []})

    findings = check.run_all(harness_dir, write=True, repo_root=repo)

    # check_proof_liveness passes and restamps last_verified_sha to
    # current_head in this same pass; check_stale_memory (run after the
    # reload) must see that fresh sha, not the pre-restamp one, and so
    # must find nothing stale.
    stale_findings = [f for f in findings if f.check_id == "memory.stale"]
    assert stale_findings == []
    on_disk = check.load_yaml(harness_dir / "learned" / "invariants" / f"{inv_id}.yaml")
    assert on_disk["last_verified_sha"] == current_head
    assert on_disk["proof_status"] == "passing"


# --- non-vacuity of discovery (team-lead directive, post-U1-review) -----------


def test_discovery_non_vacuous_flags_zero_tasks() -> None:
    findings = check.check_discovery_non_vacuous([], [{"id": "INV-1", "state": "ACTIVE"}], (("s", "p"),))
    assert ("discovery.vacuous", "tasks") in {(f.check_id, f.record) for f in findings}


def test_discovery_non_vacuous_flags_zero_invariants() -> None:
    findings = check.check_discovery_non_vacuous([{"id": "T"}], [], (("s", "p"),))
    assert ("discovery.vacuous", "invariants") in {(f.check_id, f.record) for f in findings}


def test_discovery_non_vacuous_flags_invariants_with_no_active_state() -> None:
    findings = check.check_discovery_non_vacuous(
        [{"id": "T"}], [{"id": "INV-1", "state": "SUPERSEDED"}], (("s", "p"),)
    )
    assert ("discovery.vacuous", "invariants.active") in {(f.check_id, f.record) for f in findings}


def test_discovery_non_vacuous_flags_empty_doc_pointer_registry() -> None:
    findings = check.check_discovery_non_vacuous([{"id": "T"}], [{"id": "INV-1", "state": "ACTIVE"}], ())
    assert ("discovery.vacuous", "doc_pointers") in {(f.check_id, f.record) for f in findings}


def test_discovery_non_vacuous_clean_when_everything_present() -> None:
    findings = check.check_discovery_non_vacuous(
        [{"id": "T"}], [{"id": "INV-1", "state": "ACTIVE"}], (("s", "p"),)
    )
    assert findings == []


def test_schema_conformance_flags_empty_vocabulary_instead_of_silently_passing() -> None:
    """The bug this directive caught directly: `if status_vocab and status
    not in status_vocab` used to no-op the instant SCHEMA.yaml's
    vocabularies key went missing or empty — exactly the
    check_revisions-returns-(mutated, new)-and-the-test-discards-`new`
    shape. A task with an obviously bogus status must still be reported,
    as a vacuous-schema finding, not silently pass."""
    findings = check.check_schema_conformance({}, [{"id": "TASK-9", "status": "not-a-real-status"}])
    assert findings == [
        check.Finding(
            True,
            "discovery.vacuous",
            "SCHEMA.yaml",
            "vocabularies.status/gate_status is empty or missing — schema conformance "
            "cannot be trusted against an empty vocabulary",
        )
    ]


# --- 7. doc pointers -----------------------------------------------------------


def test_doc_pointers_flags_a_missing_authoritative_file(tmp_path: Path) -> None:
    findings = check.check_doc_pointers(repo_root=tmp_path, pointers=(("CLAUDE.md", "MISSING_LOOP.md"),))
    assert findings == [
        check.Finding(True, "doc.pointer", "MISSING_LOOP.md", "named as authoritative by CLAUDE.md, but does not exist on disk")
    ]


def test_doc_pointers_clean_when_file_exists(tmp_path: Path) -> None:
    (tmp_path / "PRESENT.md").write_text("x", encoding="utf-8")
    findings = check.check_doc_pointers(repo_root=tmp_path, pointers=(("CLAUDE.md", "PRESENT.md"),))
    assert findings == []


# --- 8. kickoff/ledger contradiction -------------------------------------------


def test_kickoff_contradiction_flags_next_phase_with_a_passing_task() -> None:
    kickoff = {"phases": [{"id": 1, "name": "Phase 1", "status": "next"}]}
    task = {"id": "TASK-0002", "phase": 1, "gates": {"developer_loop": _gate(status="pass")}}

    findings = check.check_kickoff_consistency(kickoff, [task])

    assert findings == [
        check.Finding(
            True,
            "kickoff.contradiction",
            "phase 1",
            "kickoff.yaml marks phase 1 as 'next' (not started) but task(s) ['TASK-0002'] "
            "in that phase already have a passing gate",
        )
    ]


def test_kickoff_no_contradiction_when_phase_genuinely_not_started() -> None:
    kickoff = {"phases": [{"id": 1, "name": "Phase 1", "status": "next"}]}
    task = {"id": "TASK-0002", "phase": 1, "gates": {"developer_loop": _gate(status="pending")}}
    assert check.check_kickoff_consistency(kickoff, [task]) == []


def test_kickoff_contradiction_flags_not_started_phase_with_a_passing_task() -> None:
    """MEDIUM finding from the adversarial review: f9ff680 renamed
    kickoff.yaml's live vocabulary from 'next' to
    'not-started'/'in-progress'/'complete' without this check's match
    condition following — it went dead against live data, since no phase
    can carry the literal string 'next' any more. NOT_STARTED_STATUSES
    covers both spellings."""
    kickoff = {"phases": [{"id": 2, "name": "Phase 2", "status": "not-started"}]}
    task = {"id": "TASK-0009", "phase": 2, "gates": {"developer_loop": _gate(status="pass")}}

    findings = check.check_kickoff_consistency(kickoff, [task])

    assert len(findings) == 1
    assert "not-started" in findings[0].message


def test_kickoff_no_contradiction_when_not_started_phase_has_no_passing_task() -> None:
    kickoff = {"phases": [{"id": 2, "name": "Phase 2", "status": "not-started"}]}
    task = {"id": "TASK-0009", "phase": 2, "gates": {"developer_loop": _gate(status="pending")}}
    assert check.check_kickoff_consistency(kickoff, [task]) == []


def test_kickoff_no_contradiction_when_status_already_matches() -> None:
    kickoff = {"phases": [{"id": 1, "name": "Phase 1", "status": "in-progress"}]}
    task = {"id": "TASK-0002", "phase": 1, "gates": {"developer_loop": _gate(status="pass")}}
    assert check.check_kickoff_consistency(kickoff, [task]) == []


# --- kickoff.py's blocking banner (M1.8, kickoff.py stays read-only) ----------


def test_kickoff_prints_blocking_banner_on_ledger_contradiction(tmp_path: Path) -> None:
    """kickoff.yaml marks phase 1 'next' (not started) but the task ledger
    already shows a passing gate for a phase-1 task — the real TASK-0002
    defect. kickoff.py stays read-only (see its module docstring): it
    reports the contradiction via check.py's own derive-and-compare logic,
    it never rewrites kickoff.yaml."""
    harness_dir = tmp_path / ".harness"
    (harness_dir / "product_build_memory.md").parent.mkdir(parents=True, exist_ok=True)
    (harness_dir / "product_build_memory.md").write_text("", encoding="utf-8")
    _write_yaml(
        harness_dir / "kickoff.yaml",
        {"project": "fixture", "phases": [{"id": 1, "name": "Workspace", "status": "next"}]},
    )
    _write_yaml(
        harness_dir / "tasks" / "TASK-0002.yaml",
        {"id": "TASK-0002", "phase": 1, "status": "done", "gates": {"developer_loop": _gate(status="pass")}},
    )
    before = (harness_dir / "kickoff.yaml").read_text(encoding="utf-8")

    report = kickoff.build_report(harness_dir)

    assert report.startswith("BLOCKING:")
    assert "phase 1" in report
    assert (harness_dir / "kickoff.yaml").read_text(encoding="utf-8") == before


def test_kickoff_no_banner_when_ledger_is_consistent(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    (harness_dir / "product_build_memory.md").parent.mkdir(parents=True, exist_ok=True)
    (harness_dir / "product_build_memory.md").write_text("", encoding="utf-8")
    _write_yaml(
        harness_dir / "kickoff.yaml",
        {"project": "fixture", "phases": [{"id": 1, "name": "Workspace", "status": "next"}]},
    )
    _write_yaml(
        harness_dir / "tasks" / "TASK-0002.yaml",
        {
            "id": "TASK-0002",
            "phase": 1,
            "title": "Workspace slice",
            "status": "proposed",
            "gates": {"developer_loop": _gate(status="pending")},
        },
    )

    report = kickoff.build_report(harness_dir)

    assert not report.startswith("BLOCKING:")


def test_kickoff_main_exits_nonzero_on_ledger_contradiction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness_dir = tmp_path / ".harness"
    (harness_dir / "product_build_memory.md").parent.mkdir(parents=True, exist_ok=True)
    (harness_dir / "product_build_memory.md").write_text("", encoding="utf-8")
    _write_yaml(
        harness_dir / "kickoff.yaml",
        {"project": "fixture", "phases": [{"id": 1, "name": "Workspace", "status": "next"}]},
    )
    _write_yaml(
        harness_dir / "tasks" / "TASK-0002.yaml",
        {"id": "TASK-0002", "phase": 1, "status": "done", "gates": {"developer_loop": _gate(status="pass")}},
    )
    monkeypatch.setattr("sys.argv", ["kickoff", "--harness-dir", str(harness_dir)])

    assert kickoff.main() == 1


# --- orchestration / CLI -------------------------------------------------------


def test_run_all_is_clean_on_a_fully_consistent_fixture(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", SCHEMA_FIXTURE)
    # Fix 16 U2: a task owes an analysis file unless its tier says otherwise
    # — `tier: exempt` is the consistent record for a fixture task that
    # carries none (see tests/harness/test_check_analysis_completeness.py).
    _write_yaml(
        harness_dir / "tasks" / "TASK-0001.yaml",
        {"id": "TASK-0001", "phase": 0, "status": "proposed", "tier": "exempt", "gates": {"developer_loop": _gate()}},
    )
    _write_yaml(
        harness_dir / "kickoff.yaml",
        {"project": "fixture", "phases": [{"id": 0, "name": "Phase 0", "status": "next"}]},
    )
    test_file = tmp_path / "tests" / "test_ok.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_ok(): assert True\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0050", "tests/test_ok.py", "python3 -m pytest -q tests/test_ok.py")
    _write_yaml(harness_dir / "learned" / "invariants" / "INV-TEST-0050.yaml", inv)
    _write_yaml(
        harness_dir / "learned" / "evals" / "README.yaml",
        {"evals": [{"invariant": "INV-TEST-0050", "proves": "x", "location": "tests/test_ok.py", "status": "passing"}]},
    )

    (tmp_path / "PRESENT.md").write_text("x", encoding="utf-8")
    (harness_dir / "attestation-paths.yaml").write_text(
        "version: 1\npatterns:\n  - '^docs/dreams/[^/]+\\.md$'\n", encoding="utf-8"
    )
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", _ALL_CATEGORIES_ABSENT_DECLARATION)
    findings = check.run_all(
        harness_dir, write=False, repo_root=tmp_path, doc_pointers=(("CLAUDE.md", "PRESENT.md"),)
    )

    assert findings == []


def test_main_exits_nonzero_when_a_blocking_finding_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness_dir = _make_harness(
        tmp_path,
        tasks=[{"id": "TASK-0002", "phase": 1, "status": "done", "gates": {}}],
    )
    monkeypatch.setattr("sys.argv", ["check", "--harness-dir", str(harness_dir)])

    exit_code = check.main()

    assert exit_code == 1


def test_main_exits_zero_when_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """"Clean" means genuinely populated and free of violations — an empty
    ledger must NOT read as clean (see check_discovery_non_vacuous), so this
    fixture carries one real task and one real, passing invariant proof."""
    harness_dir = _make_harness(
        tmp_path,
        # tier: exempt — fix 16 U2 otherwise (correctly) reports the missing
        # analysis file as blocking `analysis.incomplete`.
        tasks=[{"id": "TASK-0001", "phase": 0, "status": "proposed", "tier": "exempt", "gates": {"developer_loop": _gate()}}],
    )
    test_file = tmp_path / "tests" / "test_ok.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_ok(): assert True\n", encoding="utf-8")
    inv = _active_invariant("INV-TEST-0060", "tests/test_ok.py", "python3 -m pytest -q tests/test_ok.py")
    _write_yaml(harness_dir / "learned" / "invariants" / "INV-TEST-0060.yaml", inv)
    _write_yaml(
        harness_dir / "learned" / "evals" / "README.yaml",
        {"evals": [{"invariant": "INV-TEST-0060", "proves": "x", "location": "tests/test_ok.py", "status": "passing"}]},
    )
    (tmp_path / "IMPLEMENTATION_LOOP.md").write_text("x", encoding="utf-8")
    (harness_dir / "attestation-paths.yaml").write_text(
        "version: 1\npatterns:\n  - '^docs/dreams/[^/]+\\.md$'\n", encoding="utf-8"
    )
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", _ALL_CATEGORIES_ABSENT_DECLARATION)
    monkeypatch.setattr(
        "sys.argv",
        ["check", "--harness-dir", str(harness_dir), "--repo-root", str(tmp_path)],
    )

    exit_code = check.main()

    assert exit_code == 0


def test_main_exits_nonzero_on_missing_harness_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sys.argv", ["check", "--harness-dir", str(tmp_path / "nope")])
    assert check.main() != 0


# --- the real-repo acceptance test ---------------------------------------------


# PROPERTY, not a snapshot of ledger state (team-lead directive, reopening
# U1 after U7's repairs). The prior version of this test hardcoded the five
# records check.py caught before anyone fixed them and asserted equality —
# right at the time (it proved the mechanism worked BEFORE the specimen was
# repaired, which was the whole point of the rollout ordering), but bound to
# a fact about a particular day rather than a property of check.py. U7
# completing its repair unit necessarily broke an assertion of that shape.
# That is the same defect class as INV-QA-0001 itself: evidence describing a
# STATE rather than a REVISION, so it rots the moment the state moves with
# no code change.
#
# Restated as a property: check.py must produce NO findings beyond a small,
# NAMED, OWNED exception set. Each entry below states who is fixing it and
# what clears it — an exception with no owner is an allowlist entry, and an
# allowlist that accumulates unexamined is how a validator dies. Re-verify
# this set at read time (it is expected to shrink as owners land fixes, not
# to be treated as permanent), not by trusting what a stale comment says.
#
# The real-repo acceptance property USED to live here, as
# SANCTIONED_EXCEPTIONS plus two tests running check.run_all over this
# repository. It has moved into check.py itself
# (`check_sanctioned_exceptions`, allowlist in
# `.harness/sanctioned-exceptions.yaml`).
#
# Why it moved, since removing a test always deserves an explanation: running
# check.py over the REAL ledger from inside pytest put a global, ledger-reading
# assertion inside the suite that the developer_loop gate executes. That made a
# gate's verdict a function of ledger state rather than of the code it attests,
# and it deadlocked — status: verified requires developer_loop to pass,
# developer_loop runs this test, this test fails because status: verified has
# no passing developer_loop. Worse, the assertion is global while the gate is
# per-task, so one task's finding failed every task's gate: see
# `git show 49e951d:.harness/tasks/TASK-0002.yaml`.
#
# The property is NOT weakened. check.py enforces it bidirectionally and exits
# non-zero, which is what the pytest copy was duplicating; CI already runs
# harness-check as a separate job that the pytest job needs
# (.github/workflows/python-ci.yml:17). The mechanism is tested hermetically in
# tests/harness/test_gate_does_not_read_the_ledger.py, against synthetic
# findings rather than whatever the ledger happens to hold — which is precisely
# what keeps the dependency acyclic.

# --- HAR-005: proof execution must be hermetic --------------------------------
# A bare tool name in proof.command resolves through PATH to whatever
# interpreter happens to come first in the caller's shell. That made
# INV-QA-0001's proof pass on one machine (anaconda's pytest, mypy present) and
# fail on another (framework pytest, no mypy) with no code change — so
# `proof_status: passing` was a claim about a shell, not about the code.
# Reported and reproduced as HAR-005.


def test_bind_interpreter_rewrites_a_bare_pytest_to_the_running_interpreter() -> None:
    """The fix: execute through sys.executable, which is genuinely bound.
    `python3 -m pytest` is NOT sufficient — `python3` also resolves via PATH."""
    bound, hermetic = check.bind_to_interpreter("pytest -q tests/foo.py")
    assert hermetic is True
    assert bound.startswith(f"{shlex.quote(sys.executable)} -m pytest ")
    assert bound.endswith("-q tests/foo.py")


def test_bind_interpreter_rewrites_a_bare_mypy() -> None:
    bound, hermetic = check.bind_to_interpreter("mypy src")
    assert hermetic is True
    assert bound.startswith(f"{shlex.quote(sys.executable)} -m mypy ")


def test_bind_interpreter_rewrites_python3_dash_m_pytest_too() -> None:
    """`python3 -m pytest` is PATH-resolved on `python3` itself — NOT
    sufficient on its own. bind_to_interpreter must still rebind it to
    sys.executable, not treat it as already hermetic."""
    bound, hermetic = check.bind_to_interpreter("python3 -m pytest -q tests/foo.py")
    assert hermetic is True
    assert bound == f"{shlex.quote(sys.executable)} -m pytest -q tests/foo.py"


def test_bind_interpreter_leaves_a_non_python_command_alone() -> None:
    """Playwright is a node tool; binding a Python interpreter to it would be
    wrong. Only Python tools get rebound."""
    cmd = "cd e2e && npx playwright test"
    bound, hermetic = check.bind_to_interpreter(cmd)
    assert hermetic is False
    assert bound == cmd


def test_non_hermetic_recorded_command_is_flagged() -> None:
    """The stored record must become portable too, not merely its execution.
    Deliberately a finding rather than a silent rewrite: silently normalising
    the stored value would hide exactly the drift this exists to expose."""
    inv = {
        "id": "INV-X-0001",
        "state": "ACTIVE",
        "statement": "x",
        "proof": {"path": "tests/foo.py", "command": "pytest -q tests/foo.py"},
        "proof_status": "passing",
    }
    findings = check.check_proof_command_hermetic([inv])
    assert [f.check_id for f in findings] == ["proof.non_hermetic_command"]
    assert "INV-X-0001" in findings[0].record


def test_hermetic_recorded_command_is_not_flagged() -> None:
    inv = {
        "id": "INV-X-0002",
        "state": "ACTIVE",
        "statement": "x",
        "proof": {"path": "tests/foo.py", "command": "python3 -m pytest -q tests/foo.py"},
        "proof_status": "passing",
    }
    assert check.check_proof_command_hermetic([inv]) == []
