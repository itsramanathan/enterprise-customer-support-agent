"""Fix 10 §2 — `classify_amendment(before, after, path)` diffs two versions
of a proof file's assertion inventory (`tools/harness/_assertions.py`) and
labels each touched test:

  strengthened_assertion  narrowed_expectation  weakened
  structural_only          added_scenario

One case per class per language below, plus the two cases the design calls
out explicitly: a behavioural assertion replaced by a structural one (the
`resp.json()["total"] == 3` -> `resp.status_code` example from
docs/harness-fixes/10-amendment-classifier.md), and "delete one assertion,
add an unrelated `assert True` elsewhere" — both must classify `weakened`,
not `structural_only` or `strengthened_assertion`, even though the naive
"count went up/stayed the same" heuristic they replace would have accepted
both.
"""
from __future__ import annotations

from tools.harness import _assertions


# --- Python --------------------------------------------------------------------


def test_python_bare_to_equality_is_strengthened_assertion() -> None:
    before = "def test_a():\n    assert x\n"
    after = "def test_a():\n    assert x == 1\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    assert amendment.per_test["test_a"].verdict == "strengthened_assertion"
    assert amendment.overall == "strengthened_assertion"


def test_python_not_none_to_specific_equality_is_narrowed_expectation() -> None:
    before = "def test_a():\n    assert x != None\n"
    after = "def test_a():\n    assert x == 5\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    assert amendment.per_test["test_a"].verdict == "narrowed_expectation"


def test_python_equality_reverted_to_bare_is_weakened() -> None:
    before = "def test_a():\n    assert x == 1\n"
    after = "def test_a():\n    assert x\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    verdict = amendment.per_test["test_a"]
    assert verdict.verdict == "weakened"
    assert amendment.overall == "weakened"
    assert amendment.first_weakening is not None
    assert amendment.first_weakening.test_id == "test_a"


def test_python_structural_only_change_is_structural_only() -> None:
    before = "def test_a():\n    # about to check x\n    assert x == 1\n"
    after = "def test_a():\n    # checks x is exactly 1\n    assert x == 1\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    assert amendment.per_test["test_a"].verdict == "structural_only"
    assert amendment.overall == "structural_only"


def test_python_new_test_function_is_added_scenario() -> None:
    before = "def test_a():\n    assert x == 1\n"
    after = "def test_a():\n    assert x == 1\n\n\ndef test_b():\n    assert y == 2\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    assert amendment.per_test["test_a"].verdict == "structural_only"
    assert amendment.per_test["test_b"].verdict == "added_scenario"
    assert amendment.overall == "added_scenario"


def test_python_behavioural_replaced_by_structural_is_weakened() -> None:
    """The design's own example: checking the VALUE of a field replaced by
    checking that some unrelated attribute merely exists/is truthy — a real
    regression an "assertion count did not decrease" rule would miss."""
    before = 'def test_a():\n    assert resp.json()["total"] == 3\n'
    after = "def test_a():\n    assert resp.status_code\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    assert amendment.per_test["test_a"].verdict == "weakened"
    assert amendment.overall == "weakened"


def test_python_delete_one_add_unrelated_assert_true_is_weakened() -> None:
    """The design's other named example: an assertion is deleted and a
    trivial, unrelated `assert True` is added elsewhere in the same test —
    the naive line-count rule sees "count unchanged, still >= before" and
    accepts it; this must not."""
    before = "def test_a():\n    assert x == 1\n    assert y == 2\n"
    after = "def test_a():\n    assert x == 1\n    assert True\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    assert amendment.per_test["test_a"].verdict == "weakened"
    first = amendment.first_weakening
    assert first is not None
    assert "y == 2" in (first.before_subject or "")


def test_removed_test_id_is_weakened() -> None:
    before = "def test_a():\n    assert x == 1\n\n\ndef test_b():\n    assert y == 2\n"
    after = "def test_a():\n    assert x == 1\n"

    amendment = _assertions.classify_amendment(before, after, "test_x.py")

    assert amendment.per_test["test_b"].verdict == "weakened"
    assert amendment.overall == "weakened"


# --- TypeScript ------------------------------------------------------------------


def test_ts_presence_to_value_matcher_is_strengthened_assertion() -> None:
    before = 'test("a", () => { expect(x).toBeTruthy(); });\n'
    after = 'test("a", () => { expect(x).toEqual(5); });\n'

    amendment = _assertions.classify_amendment(before, after, "spec.spec.ts")

    assert amendment.per_test["a"].verdict == "strengthened_assertion"


def test_ts_matcher_family_narrowing_is_narrowed_expectation() -> None:
    before = 'test("a", () => { expect(x).toContain(5); });\n'
    after = 'test("a", () => { expect(x).toEqual([5]); });\n'

    amendment = _assertions.classify_amendment(before, after, "spec.spec.ts")

    assert amendment.per_test["a"].verdict == "narrowed_expectation"


def test_ts_value_matcher_reverted_to_presence_is_weakened() -> None:
    before = 'test("a", () => { expect(x).toEqual(5); });\n'
    after = 'test("a", () => { expect(x).toBeTruthy(); });\n'

    amendment = _assertions.classify_amendment(before, after, "spec.spec.ts")

    assert amendment.per_test["a"].verdict == "weakened"


def test_ts_structural_only_change_is_structural_only() -> None:
    before = 'test("a", () => {\n  // check x\n  expect(x).toEqual(5);\n});\n'
    after = 'test("a", () => {\n  // check x is 5\n  expect(x).toEqual(5);\n});\n'

    amendment = _assertions.classify_amendment(before, after, "spec.spec.ts")

    assert amendment.per_test["a"].verdict == "structural_only"


def test_ts_removed_assertion_surviving_only_as_template_text_is_weakened() -> None:
    """Adversarial case: the real assertion is deleted, but its exact text
    survives inside a template literal comment-substitute. Must classify
    `weakened`, never `structural_only` — the template text must not be
    read back as a surviving assertion by the classifier any more than by
    the inventory (see test_assertion_inventory.py's phantom-template
    test)."""
    before = 'test("a", () => {\n  expect(x).toEqual(5);\n});\n'
    after = (
        'test("a", () => {\n'
        "  const note = `we used to expect(x).toEqual(5) here but removed it`;\n"
        "});\n"
    )

    amendment = _assertions.classify_amendment(before, after, "spec.spec.ts")

    assert amendment.per_test["a"].verdict == "weakened"
    assert amendment.overall == "weakened"


def test_ts_new_test_is_added_scenario() -> None:
    before = 'test("a", () => { expect(x).toEqual(5); });\n'
    after = (
        'test("a", () => { expect(x).toEqual(5); });\n'
        'test("b", () => { expect(y).toEqual(6); });\n'
    )

    amendment = _assertions.classify_amendment(before, after, "spec.spec.ts")

    assert amendment.per_test["b"].verdict == "added_scenario"
    assert amendment.overall == "added_scenario"
