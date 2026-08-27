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

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_ROOT = REPO_ROOT / "tests"

def calls_run_all_on_the_real_repo(source: str) -> bool:
    """True if `source` calls `run_all(...)` against the REAL repository.

    Parses rather than greps. The previous version matched text and required
    `repo_root=` to come first, so swapping the keyword order defeated it —
    the same shape of weakness as the defect it guards against, which is that
    a check looked at the wrong layer.

    Fires only when `repo_root` is bound to the module-level `REPO_ROOT`. The
    many hermetic calls in `tests/harness/test_check.py` pass a throwaway path
    (`tmp_path`, `repo`), and reporting those would make the guard useless by
    making it noisy.

    Known limit, stated rather than hidden: a caller who copies REPO_ROOT into
    another variable first is not detected. Closing that needs dataflow
    analysis, which is more machinery than this earns — and the copy would have
    to be deliberate, where the keyword reorder this replaces could happen by
    accident or by autoformatter.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name != "run_all":
            continue
        for keyword in node.keywords:
            if keyword.arg == "repo_root" and isinstance(keyword.value, ast.Name):
                if keyword.value.id == "REPO_ROOT":
                    return True
    return False


def _module():
    """This module itself, so the detector can be resolved at call time and a
    missing one fails a test rather than erroring collection."""
    import sys

    return sys.modules[__name__]


def _test_files() -> list[Path]:
    return sorted(TESTS_ROOT.rglob("test_*.py"))


def test_discovery_finds_test_files() -> None:
    """Non-empty before concluding no violations.

    structural-only: the guarantee this proves — "the glob enumeration
    used by the guard above actually found files" — is itself a property
    of source-file discovery, not of any runtime behaviour; there is
    nothing to execute to prove a `glob()` call returned a non-empty list
    other than calling it, which is what this test already does. (fix 12b)
    """
    files = _test_files()
    assert files, f"No test files discovered under {TESTS_ROOT}"
    assert len(files) >= 20, f"Only {len(files)} test file(s) discovered; expected the full suite."


def test_the_guard_is_not_fooled_by_argument_order() -> None:
    """The guard that protects the fix had the same class of weakness the fix
    was about: it matched text, so `run_all(write=False, repo_root=REPO_ROOT)`
    — the same call with its keywords swapped — slipped straight through.
    Verified before this test was written:

        run_all(repo_root=REPO_ROOT, write=False)   -> caught
        run_all(write=False, repo_root=REPO_ROOT)   -> MISSED

    An autoformatter could have reintroduced the deadlock silently. A guard
    against a structural problem has to read structure, not characters.
    """
    detector = getattr(_module(), "calls_run_all_on_the_real_repo", None)
    assert detector is not None, (
        "the guard has no AST-based detector, so it still matches text and can be defeated by "
        "reordering keyword arguments"
    )

    assert detector("check.run_all(repo_root=REPO_ROOT, write=False)")
    assert detector("check.run_all(write=False, repo_root=REPO_ROOT)"), (
        "reordering the keywords defeated the guard — the exact gap this test exists to close"
    )
    assert detector("run_all(repo_root=REPO_ROOT)")

    # Must NOT fire on a hermetic call against a throwaway repository, or every
    # legitimate test in test_check.py would be reported.
    assert not detector("check.run_all(repo_root=tmp_path, write=False)")
    assert not detector("check.run_all(repo_root=repo, write=False)")
    assert not detector("some_other_function(repo_root=REPO_ROOT)")


def test_no_pytest_test_runs_check_against_the_real_repository() -> None:
    """The layering rule, enumerated from the filesystem so a new violation is
    caught the day it lands rather than when someone remembers this exists."""
    offenders: list[str] = []
    for path in _test_files():
        source = path.read_text(encoding="utf-8")
        if calls_run_all_on_the_real_repo(source):
            offenders.append(str(path.relative_to(REPO_ROOT)))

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
