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
