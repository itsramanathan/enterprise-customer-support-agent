"""A proof that ran nothing must not read as a proof that passed.

All three of `risk.py`'s `_collects_and_passes` variants asked the same wrong
question — "did the command fail?" — when the question a liveness check has to
ask is "did at least one real test actually execute?"

Demonstrated against real runners, not reasoned about:

    pytest --collect-only  -> rc=0, "1 test collected"   (a skip IS collected)
    pytest -q              -> rc=0, "1 skipped"          (a skip is not a failure)

so a proof file whose only test is skipped returned `(True, ...)`. Verified
live on the pytest path, which predates this session entirely; review found the
same hole in the Vitest path and confirmed Playwright shares it.

This is the difference between "the evidence holds" and "nobody looked". A
claim resting on an all-skipped proof is indistinguishable, in the ledger, from
one resting on evidence that genuinely ran.

`gate.py` already treats a skip as a gate failure — `SKIPPED_BLOCKING_MARKER`,
because an untested claim is not a passing one. `risk.py`'s proof checks never
got the equivalent. This closes that gap in all three runners at once, because
it is one wrong question asked in three places, not three separate bugs.

Note the project rule this backs up: CLAUDE.md forbids `@skip`/`xfail`/`.skip`
outside the one deliberate SKIPPED-BLOCKING pattern. So a proof in this state
is already a policy violation — but a checker must not depend on a policy being
obeyed, or it stops being a check.
"""
from __future__ import annotations

from tools.harness import risk as risk_module


def _asserter():
    return getattr(risk_module, "proof_output_shows_a_test_ran", None)


def test_a_run_reporting_only_skips_is_not_a_pass() -> None:
    asserter = _asserter()
    assert asserter is not None, (
        "risk.py defines no proof_output_shows_a_test_ran, so every runner still reads an "
        "all-skipped proof file as passing evidence."
    )

    ran, reason = asserter("1 skipped in 0.00s")
    assert ran is False
    assert "skip" in reason.lower()


def test_a_run_reporting_real_passes_is_a_pass() -> None:
    asserter = _asserter()
    assert asserter is not None, "risk.py defines no proof_output_shows_a_test_ran"

    for output in ("3 passed in 1.20s", "Tests  2 passed (2)", "  5 passed (3.1s)"):
        ran, reason = asserter(output)
        assert ran is True, f"{output!r} was rejected: {reason}"


def test_a_run_that_passed_some_and_skipped_others_is_not_a_pass() -> None:
    """Deliberately strict, matching gate.py's own stance: a proof that is
    partly unexecuted is partly unproven, and the claim it backs cannot tell
    which part."""
    asserter = _asserter()
    assert asserter is not None, "risk.py defines no proof_output_shows_a_test_ran"

    ran, _ = asserter("1 passed, 1 skipped in 0.10s")
    assert ran is False


def test_a_run_reporting_nothing_at_all_is_not_a_pass() -> None:
    """Silence is not evidence. An empty or unrecognised summary must fail
    closed rather than be assumed fine."""
    asserter = _asserter()
    assert asserter is not None, "risk.py defines no proof_output_shows_a_test_ran"

    for output in ("", "No test files found", "collected 0 items"):
        ran, _ = asserter(output)
        assert ran is False, f"{output!r} was treated as a pass"


def test_run_proof_reports_proof_skipped_reason_code_for_an_all_skipped_pytest_file(tmp_path) -> None:
    """Fix 05: the same property, asserted against the new single runner
    (`run_proof`) rather than the old bool-returning
    `_pytest_collects_and_passes` — `outcome=FAIL`,
    `reason=proof_skipped`, not a bare `passed=False`."""
    from tools.harness._proof_runner import Outcome, ReasonCode, run_proof

    proof = tmp_path / "test_allskipped.py"
    proof.write_text(
        "import pytest\n\n\n@pytest.mark.skip(reason='probe')\ndef test_x():\n    assert False\n",
        encoding="utf-8",
    )

    result = run_proof(str(proof.relative_to(tmp_path)), tmp_path, require_narrow=False)

    assert result.outcome == Outcome.FAIL
    assert result.reason == ReasonCode.proof_skipped


def test_every_runner_applies_it(tmp_path) -> None:
    """One wrong question asked in three places, so the fix has to land in all
    three. A pytest proof whose only test is skipped must be refused."""
    proof = tmp_path / "test_allskipped.py"
    proof.write_text(
        "import pytest\n\n\n@pytest.mark.skip(reason='probe')\ndef test_x():\n    assert False\n",
        encoding="utf-8",
    )

    passed, detail = risk_module._pytest_collects_and_passes(str(proof), tmp_path)

    assert passed is False, "an all-skipped pytest proof was accepted as passing evidence"
    assert "skip" in detail.lower()
