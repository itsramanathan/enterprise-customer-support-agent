"""Fix 10 §1 — `tools/harness/_assertions.py`'s `inventory()` extracts a
per-test assertion inventory from a proof file: what does THIS test assert,
not merely how many lines mention `assert`/`expect(`.

Python side: `ast` — `ast.Assert`, `with pytest.raises(...)`, `assert_*`
helper calls (e.g. `mock.assert_called_once_with(...)`), each attributed to
the LEXICALLY ENCLOSING function, whether or not that function is itself a
`test_*` — an assertion inside a helper a test calls is attributed to the
helper, not the caller (see `test_assertions_in_a_helper_are_attributed_to_
the_helper_not_the_caller` below; this is a documented, deliberate choice,
not an oversight).

TS side: no full parser — a brace-depth tokenizer over `test(...)`/`test.
describe(...)` blocks, reusing `tests/invariants/_frontend_discovery.py`'s
comment/skipped-block stripping (the same module `page.goto` discovery
already trusts for this).
"""
from __future__ import annotations

from tools.harness import _assertions


# --- Python ------------------------------------------------------------------

_PY_SOURCE = '''\
import pytest


def _helper():
    assert 1 == 1  # inside a helper, not a test


def test_alpha():
    assert 1 == 1
    x = 2
    assert x == 2


def test_beta():
    with pytest.raises(ValueError):
        raise ValueError()


def test_gamma():
    _helper()


def test_delta(mock_obj):
    mock_obj.assert_called_once_with(5)
'''


def test_python_assert_statements_are_attributed_to_the_enclosing_function() -> None:
    inv = _assertions.inventory(_PY_SOURCE, "test_x.py")

    assert "test_alpha" in inv
    subjects = {a.subject for a in inv["test_alpha"]}
    assert subjects == {"1 == 1", "x == 2"}
    lines = {a.line for a in inv["test_alpha"]}
    assert lines == {9, 11}


def test_python_pytest_raises_is_captured() -> None:
    inv = _assertions.inventory(_PY_SOURCE, "test_x.py")

    assert "test_beta" in inv
    kinds = {a.kind for a in inv["test_beta"]}
    assert "pytest.raises" in kinds
    subjects = {a.subject for a in inv["test_beta"]}
    assert any("pytest.raises" in s and "ValueError" in s for s in subjects)


def test_assert_star_helper_calls_are_captured() -> None:
    inv = _assertions.inventory(_PY_SOURCE, "test_x.py")

    assert "test_delta" in inv
    kinds = {a.kind for a in inv["test_delta"]}
    assert "assert_helper" in kinds


def test_assertions_in_a_helper_are_attributed_to_the_helper_not_the_caller() -> None:
    """Deliberate: `test_gamma` calls `_helper()`, which contains the only
    assertion reached when `test_gamma` runs — but that assertion is
    attributed to `_helper`, not `test_gamma`. `test_gamma` itself
    contributes NO entry to the inventory."""
    inv = _assertions.inventory(_PY_SOURCE, "test_x.py")

    assert "_helper" in inv
    assert "test_gamma" not in inv


def test_python_docstrings_do_not_leak_the_word_assert() -> None:
    source = '''\
def test_only():
    """This test does not assert anything named in prose."""
    x = 1
'''
    inv = _assertions.inventory(source, "test_x.py")
    assert inv == {}


# --- TypeScript ----------------------------------------------------------------


_TS_SOURCE = '''\
import { test, expect } from "../fixtures";

test("multi checks", async ({ page }) => {
  expect(a).toBe(1); expect(b).toBe(2);
  expect(c)
    .toEqual(3);
  expect(d).not.toBeNull();
});

test.describe("suite", () => {
  test("case one", async ({ page }) => {
    expect(x).toBeTruthy();
  });
});

test.skip("disabled", async ({ page }) => {
  expect(z).toBe(0);
});
'''


def test_ts_several_expects_on_one_line_are_all_captured() -> None:
    inv = _assertions.inventory(_TS_SOURCE, "spec.spec.ts")

    assert "multi checks" in inv
    subjects = {a.subject for a in inv["multi checks"]}
    assert len(inv["multi checks"]) == 4
    assert any("toBe(1)" in s for s in subjects)
    assert any("toBe(2)" in s for s in subjects)


def test_ts_multiline_chain_is_captured() -> None:
    inv = _assertions.inventory(_TS_SOURCE, "spec.spec.ts")

    subjects = {a.subject for a in inv["multi checks"]}
    assert any("toEqual(3)" in s for s in subjects)


def test_ts_not_matcher_is_captured_with_a_distinguishing_kind() -> None:
    inv = _assertions.inventory(_TS_SOURCE, "spec.spec.ts")

    not_assertions = [a for a in inv["multi checks"] if "toBeNull" in a.subject]
    assert len(not_assertions) == 1
    assert not_assertions[0].kind == "expect.not"
    assert ".not." in not_assertions[0].subject or ".not" in not_assertions[0].subject


def test_ts_nested_describe_produces_a_qualified_test_id() -> None:
    inv = _assertions.inventory(_TS_SOURCE, "spec.spec.ts")

    assert "suite > case one" in inv


def test_ts_skipped_block_is_excluded() -> None:
    inv = _assertions.inventory(_TS_SOURCE, "spec.spec.ts")

    assert "disabled" not in inv
    assert not any("toBe(0)" in a.subject for group in inv.values() for a in group)


_TS_PHANTOM_SOURCE = '''\
test("phantom", async ({ page }) => {
  const msg = `we used to expect(b).toBe(2) here but that check was removed`;
  expect(a).toBe(1);
});
'''


def test_ts_expect_shaped_text_inside_a_template_literal_is_not_a_phantom_assertion() -> None:
    """Adversarial case the retired test_risk_amendment_second_layer.py
    pinned against the old line-counting rule: text that merely LOOKS like
    an assertion, sitting inside a template literal, must never be
    extracted as a real one — only the genuine `expect(a).toBe(1)` should
    appear."""
    inv = _assertions.inventory(_TS_PHANTOM_SOURCE, "spec.spec.ts")

    assert "phantom" in inv
    subjects = {a.subject for a in inv["phantom"]}
    assert len(inv["phantom"]) == 1
    assert any("toBe(1)" in s for s in subjects)
    assert not any("toBe(2)" in s for s in subjects)


_TS_MATCHER_STRING_SOURCE = '''\
test("draft", async ({ page }) => {
  expect(page.locator(".status")).toHaveText("draft");
});
'''


def test_ts_matcher_string_argument_value_is_preserved_not_blanked() -> None:
    """String-literal blanking must only neutralise TEXT OUTSIDE real
    assertions (see the phantom-template test above) — a real matcher
    argument's actual value has to survive so two different values are
    still distinguishable subjects, not both collapsed to the same blanked
    placeholder."""
    inv = _assertions.inventory(_TS_MATCHER_STRING_SOURCE, "spec.spec.ts")

    subjects = {a.subject for a in inv["draft"]}
    assert any("draft" in s for s in subjects)


def test_inventory_dispatches_by_file_extension() -> None:
    py_inv = _assertions.inventory("def test_a():\n    assert True\n", "tests/test_a.py")
    ts_inv = _assertions.inventory('test("a", () => { expect(1).toBe(1); });\n', "spec.spec.ts")

    assert "test_a" in py_inv
    assert "a" in ts_inv
