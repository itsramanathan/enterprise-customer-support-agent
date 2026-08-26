"""A risk claim whose only honest proof is a browser spec cannot be proven.

`risk.py` runs every proof through pytest, unconditionally
(`_collects_and_passes`, risk.py:381-385). A `.ts` Playwright spec cannot be
collected by pytest, so the claim it proves can never move off `proof: null` —
regardless of the `kind:` the claim declares.

This is not hypothetical and not cosmetic. `RISK-SCHEMA.yaml` offers browser
proof kinds; `IMPLEMENTATION_LOOP.md` step 7 makes a real Playwright run part
of the loop; and `docs/phase2-plan.md`'s definition-of-done claims 1-3 are
browser-observable by construction. TASK-0005 hit it directly: its strongest
evidence — `e2e/tests/fixture-disposal.spec.ts`, which proves a created agent
is gone once its owning test ends — could not be attached to the claim it
demonstrates, so nine claims stayed blocking and the task could not reach
`complete`.

`check.py` already solved the same problem for invariant proofs: it dispatches
on proof kind and knows how to collect-and-run a Playwright spec. The fix is to
stop risk.py assuming pytest, not to invent a new mechanism.
"""
from __future__ import annotations

from pathlib import Path

from tools.harness import risk as risk_module

REPO_ROOT = Path(__file__).resolve().parents[2]
BROWSER_PROOF = "e2e/tests/fixture-disposal.spec.ts"
PYTEST_PROOF = "tests/harness/test_duplicate_ledger_keys.py"


def _dispatcher():
    """Resolved at call time, so a missing function fails one test with a clear
    message instead of erroring this file out at collection."""
    return getattr(risk_module, "proof_kind_for", None)


def test_the_browser_proof_this_repo_actually_has_exists() -> None:
    """Anchor the test to a real file: if the spec is renamed, this fails
    loudly rather than the tests below passing against a path that proves
    nothing."""
    assert (REPO_ROOT / BROWSER_PROOF).exists(), (
        f"{BROWSER_PROOF} does not exist; update this test to name the browser proof that "
        "replaced it rather than deleting the coverage."
    )


def test_a_dot_ts_proof_is_recognised_as_a_browser_proof() -> None:
    dispatcher = _dispatcher()
    assert dispatcher is not None, (
        "risk.py defines no proof_kind_for, so it cannot tell a Playwright spec from a pytest "
        "module and runs everything through pytest."
    )

    assert dispatcher(BROWSER_PROOF) == "browser"


def test_a_python_proof_is_still_recognised_as_pytest() -> None:
    dispatcher = _dispatcher()
    assert dispatcher is not None, "risk.py defines no proof_kind_for"

    assert dispatcher(PYTEST_PROOF) == "pytest"


def test_a_browser_proof_collects_and_passes_rather_than_failing_on_pytest() -> None:
    """The behavioural claim. Before the fix this returns (False, 'collection
    failed: ...') because pytest cannot load TypeScript; after it, the spec is
    run by Playwright and genuinely passes.

    Requires the compose stack to be up, like every other browser proof in this
    repository. It must SKIP LOUDLY rather than silently pass when the stack is
    down — an unproven claim is not a passing one.
    """
    import pytest

    from tools.harness.risk import _collects_and_passes

    rc, _ = risk_module._run(["docker", "compose", "ps", "--status", "running", "postgres"], REPO_ROOT)
    if rc != 0:
        pytest.skip(
            "SKIPPED-BLOCKING: compose stack is not up, so the browser proof cannot run. "
            "This is not a pass."
        )

    passed, detail = _collects_and_passes(BROWSER_PROOF, REPO_ROOT)

    assert passed, (
        f"a browser proof could not be collected and run by risk.py, so any claim resting on "
        f"one is unprovable through this tool:\n{detail[:800]}"
    )
