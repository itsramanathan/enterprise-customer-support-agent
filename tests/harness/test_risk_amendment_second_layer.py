"""A declared amendment should not be taken purely on trust.

`amendment_is_declared` made an amendment admissible when it carries a reason
and says `direction: strengthened`. Review put the obvious objection sharply:
an author who wants to WEAKEN a test can write `strengthened` with a plausible
sentence and pass. The declaration turns a silent edit into a signed statement
a reviewer can catch — but the mechanical gate itself can be talked around.

Worse, the write-up in `docs/harness-defects-2026-08-26.md` had listed three
fix shapes "roughly in order of preference" and the shipped fix was the one
ranked LAST. The first — compare the proof across the touching commits — is the
one that cannot be talked around by a sentence.

This adds that first shape as a SECOND LAYER, not a replacement. The
declaration stays (it carries the human reason a reviewer needs); this checks
the declaration against what the commits actually did. A proof that lost
assertions while claiming to be strengthened is refused no matter how good the
sentence is.

Deliberately coarse: counting assertion-bearing lines, not parsing semantics. A
coarse automatic check that catches the lazy bad-faith case is worth more than
an exact one that never ships — the same reasoning as the zero-collection check
catching broken imports without understanding them.
"""
from __future__ import annotations

from tools.harness import risk as risk_module


def _counter():
    return getattr(risk_module, "count_assertions", None)


def test_counts_python_assertions() -> None:
    counter = _counter()
    assert counter is not None, (
        "risk.py defines no count_assertions, so a declared 'strengthened' amendment is taken "
        "purely on trust — nothing compares the claim against what the commits did."
    )

    source = "def test_a():\n    assert x == 1\n    assert y\n"
    assert counter(source, "tests/x.py") == 2


def test_counts_playwright_expectations() -> None:
    counter = _counter()
    assert counter is not None, "risk.py defines no count_assertions"

    source = 'test("t", async () => {\n  await expect(a).toBeVisible();\n  expect(b).toBe(2);\n});\n'
    assert counter(source, "e2e/tests/x.spec.ts") == 2


def test_does_not_count_the_word_assert_inside_a_comment_or_string() -> None:
    """Or the count could be inflated by writing the word in prose — which is
    precisely the bad-faith move this layer exists to make harder."""
    counter = _counter()
    assert counter is not None, "risk.py defines no count_assertions"

    source = '# assert this is not counted\nS = "assert neither is this"\ndef test_a():\n    assert x\n'
    assert counter(source, "tests/x.py") == 1


def test_a_weakening_disguised_as_strengthening_is_refused() -> None:
    """The whole point. Assertions went DOWN while the declaration says they
    went up."""
    verifier = getattr(risk_module, "amendment_is_consistent_with_diff", None)
    assert verifier is not None, "risk.py defines no amendment_is_consistent_with_diff"

    before = "def test_a():\n    assert x == 1\n    assert y == 2\n    assert z == 3\n"
    after = "def test_a():\n    assert x == 1\n"

    assert verifier(before, after, "tests/x.py") is False


def test_a_genuine_strengthening_is_accepted() -> None:
    verifier = getattr(risk_module, "amendment_is_consistent_with_diff", None)
    assert verifier is not None, "risk.py defines no amendment_is_consistent_with_diff"

    before = "def test_a():\n    assert x\n"
    after = "def test_a():\n    assert x == 1\n    assert y is not None\n"

    assert verifier(before, after, "tests/x.py") is True


def test_an_equal_count_is_accepted() -> None:
    """Tightening an assertion without adding one — `assert x` becoming
    `assert x == 1` — is a real strengthening the count cannot see. Refusing it
    would punish the commonest honest correction, so equality passes and the
    reviewer judges the substance."""
    verifier = getattr(risk_module, "amendment_is_consistent_with_diff", None)
    assert verifier is not None, "risk.py defines no amendment_is_consistent_with_diff"

    before = "def test_a():\n    assert x\n"
    after = "def test_a():\n    assert x == 1\n"

    assert verifier(before, after, "tests/x.py") is True


# --- shapes the first counter could not see --------------------------------
#
# Found by review running adversarial source through count_assertions rather
# than reading it. The stripper handled `#`, `//`, `/* */` and single-line
# quotes, but not Python triple-quoted docstrings or JS/TS template literals.
#
# Direction matters here. Miscounting the BEFORE side upward can mask a real
# weakening: a proof that dropped an assertion still looks non-decreasing if
# prose in its docstring was counted as an assertion. Every test file in this
# repository carries long docstrings, and several use the word "assert" in
# prose describing what they check — so this is the shape most likely to occur,
# not a hypothetical.

def test_prose_in_a_python_docstring_is_not_counted(tmp_path) -> None:
    counter = _counter()
    assert counter is not None, "risk.py defines no count_assertions"

    source = (
        'def test_a():\n'
        '    """Docstring.\n'
        '\n'
        '    assert this line is prose describing the test, not an assertion.\n'
        '    """\n'
        '    assert x == 1\n'
    )

    assert counter(source, "tests/x.py") == 1


def test_text_inside_a_template_literal_is_not_counted() -> None:
    counter = _counter()
    assert counter is not None, "risk.py defines no count_assertions"

    source = (
        'test("t", async () => {\n'
        '  const msg = `run expect(foo).toBe(bar) to check this`;\n'
        '  await expect(a).toBeVisible();\n'
        '});\n'
    )

    assert counter(source, "e2e/tests/x.spec.ts") == 1


def test_a_docstring_cannot_disguise_a_weakening() -> None:
    """The consequence, end to end: a proof that genuinely LOST an assertion
    must still be refused even when its docstring mentions the word."""
    verifier = getattr(risk_module, "amendment_is_consistent_with_diff", None)
    assert verifier is not None, "risk.py defines no amendment_is_consistent_with_diff"

    before = 'def test_a():\n    assert x == 1\n    assert y == 2\n'
    after = (
        'def test_a():\n'
        '    """We assert the thing.\n'
        '\n'
        '    assert mentioned again in prose.\n'
        '    """\n'
        '    assert x == 1\n'
    )

    assert verifier(before, after, "tests/x.py") is False


def test_assertion_text_on_a_template_literals_opening_line_is_not_counted() -> None:
    """The narrower sibling of the docstring gap, found by review after the
    docstring fix landed.

    `in_template` is set when a line has an odd number of backticks, but that
    line then FALLS THROUGH to the counting step, and the regex can only strip
    a complete `...` pair — so assertion-shaped text after an unterminated
    opening backtick stays exposed and is counted.

    Direction is why this matters rather than being a curiosity: like the
    docstring case and unlike the two-expects-on-one-line case, it INFLATES a
    count. Inflating the "before" side of a proof_amended comparison is what
    lets a real weakening pass as non-decreasing — the exact masking the whole
    second layer exists to prevent, narrowed to a multi-line template whose
    opening line happens to contain assertion-shaped text. This repository's
    e2e specs build a lot of multi-line assertion-failure messages.
    """
    counter = _counter()
    assert counter is not None, "risk.py defines no count_assertions"

    source = (
        "const msg = `the check calls expect(foo).toBe(bar) inside\n"
        "a multi-line message that keeps going\n"
        "and ends here`;\n"
        "expect(1).toBe(1);\n"
    )

    assert counter(source, "e2e/tests/x.spec.ts") == 1


def test_a_multi_line_template_cannot_disguise_a_weakening() -> None:
    """The consequence end to end, matching the docstring case's test: a proof
    that genuinely lost an assertion is still refused when a template literal
    inflates the earlier count."""
    verifier = getattr(risk_module, "amendment_is_consistent_with_diff", None)
    assert verifier is not None, "risk.py defines no amendment_is_consistent_with_diff"

    before = "expect(a).toBe(1);\nexpect(b).toBe(2);\n"
    after = (
        "const msg = `we used to expect(b).toBe(2) here but\n"
        "that check was removed`;\n"
        "expect(a).toBe(1);\n"
    )

    assert verifier(before, after, "e2e/tests/x.spec.ts") is False
