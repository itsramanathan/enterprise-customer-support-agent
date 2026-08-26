"""A claim can declare one sort of evidence and attach another.

`proof_kind_for()` decides which PROGRAM runs a proof, from the file
extension. That was the right call for dispatch — dispatching on the claim's
declared `kind:` would hand a Python file to Playwright's collector whenever a
label was wrong, which is a worse failure than the one it replaced.

But nothing checks the two AGREE. A claim can say `kind: api` while its proof
is `something.spec.ts`, or `kind: browser` with a `.py` proof, and verify will
run it through the extension-correct runner and mark it passing. The label a
human reads and the evidence that actually ran can disagree with no complaint —
which is precisely the mislabelling that D1's own rationale named as the reason
not to dispatch on declared kind. The dispatch was fixed; the consistency check
it implied was not built.

This matters for Phase 2 specifically: its definition-of-done claims are
browser-observable by construction, so `kind: browser` is about to become
common, and a mislabelled one would look identical to a correct one in the
ledger.
"""
from __future__ import annotations

from tools.harness import risk as risk_module


def _checker():
    return getattr(risk_module, "kind_matches_proof", None)


def test_browser_kind_with_a_typescript_proof_agrees() -> None:
    checker = _checker()
    assert checker is not None, (
        "risk.py defines no kind_matches_proof, so a claim's declared kind is never compared "
        "with the runner its proof file actually resolves to."
    )

    assert checker({"kind": "browser", "proof": "e2e/tests/x.spec.ts"}) is True


def test_browser_kind_with_a_python_proof_is_a_mismatch() -> None:
    checker = _checker()
    assert checker is not None, "risk.py defines no kind_matches_proof"

    assert checker({"kind": "browser", "proof": "tests/api/test_x.py::test_y"}) is False


def test_a_non_browser_kind_with_a_typescript_proof_is_a_mismatch() -> None:
    """The direction that actually happened in this repo's history: a claim
    whose real proof is a Playwright spec, labelled as something pytest-shaped
    because that was the only kind the tool could run."""
    checker = _checker()
    assert checker is not None, "risk.py defines no kind_matches_proof"

    assert checker({"kind": "api", "proof": "e2e/tests/x.spec.ts"}) is False


def test_pytest_shaped_kinds_with_python_proofs_agree() -> None:
    checker = _checker()
    assert checker is not None, "risk.py defines no kind_matches_proof"

    for kind in ("api", "unit", "static", "infra", "interleaving"):
        assert checker({"kind": kind, "proof": "tests/api/test_x.py"}) is True, kind


def test_the_schemas_own_word_for_a_browser_proof_is_accepted() -> None:
    """RISK-SCHEMA.yaml's vocabulary calls this kind `e2e`; check.py's invariant
    records and IMPLEMENTATION_LOOP say `browser`. Both name one idea, and a
    claim rejected over which name it used would be a tax on nothing."""
    checker = _checker()
    assert checker is not None, "risk.py defines no kind_matches_proof"

    assert checker({"kind": "e2e", "proof": "e2e/tests/x.spec.ts"}) is True
    assert checker({"kind": "e2e", "proof": "tests/api/test_x.py"}) is False


def test_a_claim_with_no_proof_is_not_a_mismatch() -> None:
    """An unproven claim is the honest pre-implementation state and is already
    reported by verify's own no-proof error. It must not ALSO be reported as a
    labelling mismatch, or every fresh risk YAML would emit two errors per
    claim for one condition."""
    checker = _checker()
    assert checker is not None, "risk.py defines no kind_matches_proof"

    assert checker({"kind": "browser", "proof": None}) is True
    assert checker({"kind": "browser"}) is True


def test_lint_reports_a_mismatched_claim(tmp_path) -> None:
    """End to end through the linter, not just the predicate: a mismatch has to
    actually surface to the author."""
    lint = getattr(risk_module, "lint_risk", None)
    assert lint is not None, "risk.py defines no lint_risk to hook the check into"
