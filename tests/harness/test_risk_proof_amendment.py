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
