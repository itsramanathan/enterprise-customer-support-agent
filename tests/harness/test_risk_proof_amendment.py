"""The mutation-surface rule cannot tell strengthening a test from weakening one.

`risk.py` hard-errors when a proof file is touched by more than one of the
task's own commits (risk.py's `_commits_touching` check). The intent is right:
a proof edited until it agrees with the code is not a proof. The rule counts
COMMITS, so it cannot distinguish the two opposite cases it conflates —
weakening a test after watching it fail, and strengthening one after watching
it pass for the wrong reason.

TASK-0005 did the second, twice, and both are the most valuable commits in it:

  - `test_the_suite_reads_the_same_env_file_docker_compose_does` first asserted
    the substring ".env", which passed instantly and vacuously because
    `process.env.CI` already contains it. Tightened to the path literal.
  - `agents-pagination.spec.ts` pinned an absolute row count while parallel
    workers mutated the table, and had a path where it owned zero agents and
    asserted over an empty set.

Under a commit-counting rule a task is rewarded for getting tests right first
time and punished for noticing they were wrong — and the only other way to
satisfy it is to not record the correction, which is the history-tidying the
harness exists to prevent.

The replacement is not "allow it silently": an amendment must be DECLARED on
the claim, with a reason, so the edit is on the record and a reviewer can
judge it. Undeclared amendments still fail.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from tools.harness import risk as risk_module

REPO_ROOT = Path(__file__).resolve().parents[2]


def _checker():
    return getattr(risk_module, "amendment_is_declared", None)


def test_an_undeclared_amendment_is_still_refused() -> None:
    """The rule keeps its teeth. A proof touched more than once with nothing
    said about it is exactly the case the original rule was written for."""
    checker = _checker()
    assert checker is not None, (
        "risk.py defines no amendment_is_declared, so a proof touched by more than one of the "
        "task's commits is still a hard error regardless of why it was touched."
    )

    claim = {"proof": "tests/api/test_agents_pagination.py"}

    assert checker(claim) is False


def test_a_declared_amendment_with_a_reason_is_accepted() -> None:
    """A correction that says what it did, and why, is admissible evidence
    rather than a violation."""
    checker = _checker()
    assert checker is not None, "risk.py defines no amendment_is_declared"

    claim = {
        "proof": "tests/api/test_agents_pagination.py",
        "proof_amended": {
            "reason": (
                "Tightened: the first version asserted the substring '.env', which "
                "process.env.CI already satisfies, so it passed without checking anything."
            ),
            "direction": "strengthened",
        },
    }

    assert checker(claim) is True


def test_an_amendment_declared_without_a_reason_is_refused() -> None:
    """A checkbox is not a justification. If declaring an amendment were free,
    the rule would be advisory and every amendment would carry the flag."""
    checker = _checker()
    assert checker is not None, "risk.py defines no amendment_is_declared"

    assert checker({"proof": "x.py", "proof_amended": {}}) is False
    assert checker({"proof": "x.py", "proof_amended": {"direction": "strengthened"}}) is False
    assert checker({"proof": "x.py", "proof_amended": {"reason": "   "}}) is False


def test_an_amendment_claiming_to_weaken_is_refused() -> None:
    """`direction` is not decoration. A weakening is precisely what the
    original rule exists to stop, so declaring one honestly must still fail —
    the declaration makes it visible, not permitted."""
    checker = _checker()
    assert checker is not None, "risk.py defines no amendment_is_declared"

    claim = {
        "proof": "x.py",
        "proof_amended": {"reason": "relaxed the assertion so the suite goes green", "direction": "weakened"},
    }

    assert checker(claim) is False


# --------------------------------------------------------------------------
# Fix 10: verify_risk end-to-end, using classify_amendment instead of the
# assertion-count rule (count_assertions/amendment_is_consistent_with_diff,
# deleted).
# --------------------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(cwd: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=cwd, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=cwd, check=True)


def _commit_all(cwd: Path, message: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=cwd, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=cwd, check=True)
    return _git(cwd, "rev-parse", "HEAD")


def _low_risk_doc(proof: str, **claim_overrides: object) -> dict:
    """No denial row, no illegal transition, no contended resource, no
    required/below-UI trust input, production_impacting: False — the same
    "genuinely low-risk, no property_framing needed" shape
    test_risk.py's own `_low_risk_surface` uses, so these end-to-end tests
    exercise ONLY the amendment-classification path, not the unrelated
    HAR-004 property-framing gate."""
    return {
        "task": "TASK-9999",
        "production_impacting": False,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "surfaces": [
            {
                "id": "list-things",
                "route": "GET /api/v1/things",
                "actors": {
                    "matrix": [{"role": "member", "allowed": True, "expect": 200}],
                    "equivalent_verbs": [],
                },
                "state": {"persists": [], "before": "n/a", "after": "n/a", "illegal_transitions": []},
                "atomicity": {"mechanism": "none", "midway_failure": "read-only, nothing to roll back"},
                "concurrency": {"contended": [], "interleavings": [], "accepted_race": None},
                "trust": {"inputs": [], "below_ui_reachable": False},
                "evidence": [
                    {
                        "claim": "member can list things",
                        "proof": proof,
                        "kind": "api",
                        "disposition": "blocking",
                        "required_by": "production",
                        "verified_sha": None,
                        **claim_overrides,
                    }
                ],
            }
        ],
    }


def test_structural_only_amendment_needs_no_declaration(tmp_path) -> None:
    """A proof touched twice within the task, but the second touch changed
    only a comment — classify_amendment sees structural_only, and verify
    must not demand a proof_amended declaration for it (today it always
    does, for ANY second touch — the friction the review names)."""
    _init_repo(tmp_path)

    (tmp_path / "test_x.py").write_text(
        "def test_it():\n"
        "    # about to check the thing\n"
        "    assert True\n"
    )
    first_commit = _commit_all(tmp_path, "RED: add failing test")

    (tmp_path / "test_x.py").write_text(
        "def test_it():\n"
        "    # confirms the thing is true\n"
        "    assert True\n"
    )
    second_commit = _commit_all(tmp_path, "reword the comment, no behaviour change")

    doc = _low_risk_doc("test_x.py::test_it")
    task = {"commits": [first_commit, second_commit]}
    result = risk_module.verify_risk(doc, repo_root=tmp_path, task=task)

    assert result.ok is True
    assert not any("mutation surface" in e for e in result.errors)


def test_weakened_amendment_is_refused_with_line_numbers_even_when_declared(tmp_path) -> None:
    """A declaration cannot rescue a genuine weakening — classify_amendment
    says so, with the removed assertion's subject and line number, and
    verify must surface both in the error rather than the old generic
    'was modified in N commits' message."""
    _init_repo(tmp_path)

    (tmp_path / "test_x.py").write_text(
        "def test_it():\n"
        "    assert resp.json()['total'] == 3\n"
    )
    first_commit = _commit_all(tmp_path, "RED: add failing test")

    (tmp_path / "test_x.py").write_text(
        "def test_it():\n"
        "    assert resp.status_code\n"
    )
    second_commit = _commit_all(tmp_path, "loosen the check")

    doc = _low_risk_doc(
        "test_x.py::test_it",
        proof_amended={
            "reason": "simplified the check to avoid a flaky JSON parse in CI, still meaningful",
            "direction": "strengthened",
        },
    )
    task = {"commits": [first_commit, second_commit]}
    result = risk_module.verify_risk(doc, repo_root=tmp_path, task=task)

    assert result.ok is False
    assert any("weakened" in e for e in result.errors)
    assert any("total" in e for e in result.errors)
    assert any(":2" in e or "line 2" in e for e in result.errors)
