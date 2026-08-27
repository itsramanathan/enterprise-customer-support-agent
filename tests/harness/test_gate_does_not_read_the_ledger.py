"""A gate that validates a task must not depend on the ledger it writes to.

The deadlock, observed live and confirmed by independent analysis:

  1. `TASK-0005.status: verified`
  2. entailment requires `developer_loop` to be a provenance-complete pass
  3. `developer_loop` runs the whole pytest suite
  4. which includes a test that runs `check.py` over the REAL repository
  5. which fails while any unsanctioned finding exists
  6. and the finding is the one from step 2
  7. so `developer_loop` records `fail`, which keeps step 2 true

Two full convergence rounds sat at exactly one finding — a fixed point, not
slow progress. `TASK-0005.yaml`'s own failure evidence quotes the finding about
itself.

It is not confined to one task, either. `git show
49e951d:.harness/tasks/TASK-0002.yaml` records TASK-0002's `developer_loop`
failing and citing `('entailment.verified', 'TASK-0005.developer_loop')` — one
sick task fails EVERY task's gate, because the assertion is global while the
gate is per-task.

The root cause is a layering violation: **the gate's outcome is a function of
current ledger state rather than of the code revision it attests.** A
ledger-reading global assertion executed inside a ledger-writing per-task gate
is self-referential by construction.

The fix is to put the property where it belongs. `check.py` owns the ledger and
already exits non-zero on any blocking finding; the pytest copy duplicated that
exit code from inside the gate. Moving it makes the dependency acyclic — gates
attest code, `check.py` attests the ledger, and it runs after gates. CI already
has that shape: `.github/workflows/python-ci.yml:17` runs `harness-check` as a
separate job that the pytest job `needs:`.

This is NOT weakening the property. It stays enforced, by its owner, and
`check.py`'s mechanism is tested here hermetically — against synthetic
findings, not against whatever the real ledger happens to hold.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_ROOT = REPO_ROOT / "tests"

# A test that calls check.run_all against the real repository. That is the
# shape that closes the loop: any such call inside pytest makes a gate's
# verdict depend on ledger state.
_REAL_REPO_RUN_ALL = re.compile(r"run_all\s*\(\s*repo_root\s*=\s*REPO_ROOT")


def _test_files() -> list[Path]:
    return sorted(TESTS_ROOT.rglob("test_*.py"))


def test_discovery_finds_test_files() -> None:
    """Non-empty before concluding no violations."""
    files = _test_files()
    assert files, f"No test files discovered under {TESTS_ROOT}"
    assert len(files) >= 20, f"Only {len(files)} test file(s) discovered; expected the full suite."


def test_no_pytest_test_runs_check_against_the_real_repository() -> None:
    """The layering rule, enumerated from the filesystem so a new violation is
    caught the day it lands rather than when someone remembers this exists."""
    offenders: list[str] = []
    for path in _test_files():
        source = path.read_text(encoding="utf-8")
        for number, line in enumerate(source.splitlines(), start=1):
            if _REAL_REPO_RUN_ALL.search(line):
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{number}: {line.strip()}")

    assert not offenders, (
        "these tests run check.py against the REAL ledger from inside pytest, which the "
        "developer_loop gate executes — so the gate's verdict depends on ledger state and a "
        "single finding deadlocks every task's gate:\n  " + "\n  ".join(offenders)
    )


def test_check_owns_the_sanctioned_exception_property() -> None:
    """What moved, must land. check.py has to enforce the property that left
    pytest, or this change would be a deletion wearing a refactor's clothes."""
    from tools.harness import check as check_module

    enforcer = getattr(check_module, "apply_sanctioned_exceptions", None)
    assert enforcer is not None, (
        "check.py defines no apply_sanctioned_exceptions, so the allowlist property is enforced "
        "NOWHERE — removing it from pytest without this is a deletion, not a move."
    )


def test_the_property_is_enforced_bidirectionally_against_synthetic_findings() -> None:
    """Hermetic: synthetic findings, not the real ledger. Both directions —
    an unsanctioned finding fails, and a sanctioned entry that no longer
    corresponds to a live finding fails too. The second half is what stops the
    allowlist accumulating into pre-forgiveness."""
    from tools.harness import check as check_module

    enforcer = getattr(check_module, "apply_sanctioned_exceptions", None)
    assert enforcer is not None, "check.py defines no apply_sanctioned_exceptions"

    finding = check_module.Finding(True, "some.check", "TASK-9999.gate", "detail")

    # Unsanctioned: still blocking. check.py's own exit code is the assertion —
    # a second finding saying "that one was not sanctioned" would duplicate it.
    untouched = enforcer(findings=[finding], sanctioned={})
    assert [f.blocking for f in untouched] == [True]

    # Sanctioned: downgraded, not hidden, and the owner stays legible.
    downgraded = enforcer(
        findings=[finding], sanctioned={("some.check", "TASK-9999.gate"): "an owner and a reason"}
    )
    assert [f.blocking for f in downgraded] == [False]
    assert "SANCTIONED" in downgraded[0].message
    assert "an owner and a reason" in downgraded[0].message

    # Dead entry: blocking. This is the half that stops an allowlist becoming
    # a place findings go to be forgotten.
    dead = enforcer(findings=[], sanctioned={("gone.check", "TASK-1111.gate"): "owner"})
    assert [f.check_id for f in dead] == ["sanctioned.dead_entry"]
    assert dead[0].blocking is True
