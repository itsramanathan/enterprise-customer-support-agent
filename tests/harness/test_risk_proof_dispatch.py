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

    Fix 05 §4: `_collects_and_passes` now defaults to `require_narrow=True`
    (risk.py verify's real rule), and `fixture-disposal.spec.ts` collects
    TWO tests — so this targets one specific title via `::`, the same
    `path::title` form `run_proof` expects, rather than the whole file.
    """
    import pytest

    from tools.harness.risk import _collects_and_passes

    rc, _ = risk_module._run(["docker", "compose", "ps", "--status", "running", "postgres"], REPO_ROOT)
    if rc != 0:
        pytest.skip(
            "SKIPPED-BLOCKING: compose stack is not up, so the browser proof cannot run. "
            "This is not a pass."
        )

    narrowed_proof = f"{BROWSER_PROOF}::creates an agent, which exists while its owning test runs"
    passed, detail = _collects_and_passes(narrowed_proof, REPO_ROOT)

    assert passed, (
        f"a browser proof could not be collected and run by risk.py, so any claim resting on "
        f"one is unprovable through this tool:\n{detail[:800]}"
    )


# --- this repo has THREE runners, not two ----------------------------------
#
# proof_kind_for's original premise was binary: .ts means browser. But
# `frontend/src/**/*.test.ts` is Vitest — 7 real files today, carrying real
# coverage (api-client, agent-status-display, draft-config, workspace,
# agent-config-diff, safe-redirect, forward-set-cookie).
#
# Misclassifying one is not a near-miss. `kind_matches_proof` would demand the
# claim be labelled `e2e`/`browser`, and `_browser_collects_and_passes` would
# hand the file to `npx playwright test` from `e2e/`, which cannot find or run
# a Vitest file at all. A Phase 2 claim citing frontend unit coverage — an
# ordinary thing to want — would hit a wall with a confusing error.
#
# Latent today, because no risk claim references a frontend test file yet. Not
# hypothetical: the files exist and are tested on every run.

VITEST_PROOF = "frontend/src/lib/api-client.test.ts"


def test_the_vitest_files_this_repo_actually_has_exist() -> None:
    """Anchor to reality: if frontend tests move or vanish, fail loudly rather
    than let the tests below assert against a path that proves nothing."""
    matches = sorted((REPO_ROOT / "frontend" / "src").rglob("*.test.ts"))
    assert matches, "no frontend *.test.ts files found; update this test rather than deleting it"
    assert (REPO_ROOT / VITEST_PROOF).exists(), f"{VITEST_PROOF} no longer exists"


def test_a_frontend_unit_test_is_not_classified_as_a_browser_proof() -> None:
    dispatcher = _dispatcher()
    assert dispatcher is not None, "risk.py defines no proof_kind_for"

    assert dispatcher(VITEST_PROOF) == "vitest", (
        "a Vitest file is being routed to Playwright, which cannot run it"
    )


def test_a_playwright_spec_is_still_a_browser_proof() -> None:
    """The distinction must be by location, not merely by extension — both are
    TypeScript."""
    dispatcher = _dispatcher()
    assert dispatcher is not None, "risk.py defines no proof_kind_for"

    assert dispatcher(BROWSER_PROOF) == "browser"


# --- fix 05: ClaimResult carries outcome/reason/target, not just a bool ------


def test_claim_result_carries_outcome_reason_and_target() -> None:
    """Fix 05 (docs/harness-fixes/05-proof-runner-outcomes.md §5): risk.py's
    ClaimResult must distinguish PASS/FAIL/BLOCKED/ERROR, not collapse
    every non-pass into the same bare `passed: False` a runner crash and a
    genuine assertion failure used to share."""
    import dataclasses

    field_names = {f.name for f in dataclasses.fields(risk_module.ClaimResult)}
    assert {"outcome", "reason", "target"} <= field_names, (
        f"ClaimResult fields are {sorted(field_names)} — missing outcome/reason/target"
    )


def test_kind_matching_accepts_a_unit_kind_for_a_vitest_proof() -> None:
    """A frontend unit test is unit-shaped evidence, not browser-shaped, so the
    labelling check must agree rather than demanding `e2e`."""
    checker = getattr(risk_module, "kind_matches_proof", None)
    assert checker is not None, "risk.py defines no kind_matches_proof"

    assert checker({"kind": "unit", "proof": VITEST_PROOF}) is True
    assert checker({"kind": "e2e", "proof": VITEST_PROOF}) is False
