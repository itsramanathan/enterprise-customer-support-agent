# Fix 10 — Classify proof amendments by behavioural effect

Closes D2's remainder and review point #10; retires the "two expects on
one line undercount" residual.

## Problem (as it is at HEAD)

`risk.py` `count_assertions` counts *lines* containing `assert`/`expect(`
(comment/docstring/template-aware). `amendment_is_consistent_with_diff` is
`after >= before`. So: two `expect()` on one line count once; replacing
`assert resp.json()["total"] == 3` with `assert resp.status_code` is
"equal" and passes; deleting an assertion but adding an unrelated `assert
True` elsewhere passes. Only `direction: strengthened` is accepted —
correct — but the evidence for "strengthened" is a line count.

## Design — per-test assertion sets, diffed structurally

### 1. `tools/harness/_assertions.py` (new)

Extract an **assertion inventory** from a proof file:

```python
@dataclass(frozen=True)
class Assertion:
    test_id: str        # "test_name" / "describe > title"
    kind: str           # python: assert | pytest.raises | expect-style call
                        # ts: expect(...).<matcher> | expect(...).not.<matcher>
    subject: str        # normalised source of the asserted expression
    line: int

def inventory(source: str, path: str) -> dict[str, frozenset[Assertion]]  # by test_id
```

- Python: `ast` — `ast.Assert`, `with pytest.raises(...)`, calls to
  `pytest.fail`, and `assert_*` helper calls, attributed to the enclosing
  `def test_*`. Subject = `ast.unparse(node.test)` normalised (whitespace).
- TS: no full parser dependency — a tokenizer that walks `test("title",
  …)` / `test.describe` blocks by brace depth and captures each
  `expect(<args>)` chain up to the matcher call (handles several per line
  and multi-line chains). Subject = `expect(<args>).<matcher>(<args>)`
  normalised. This is the same brace-walking `_frontend_discovery.py`
  already does for `page.goto` — reuse its comment/skipped-block stripping.

### 2. Classification — `classify_amendment(before, after, path) -> Amendment`

Per test present in both:
- `strengthened_assertion`: an assertion's subject was replaced by one
  that is a *superset* (same left operand, stricter matcher/comparison —
  `assert x` → `assert x == 1`; `toBeTruthy` → `toEqual(v)`), or
  assertions were added.
- `narrowed_expectation`: a matcher went from permissive to specific on
  the same subject (`toContain` → `toEqual`, `!= None` → `== v`).
- `weakened`: an assertion removed, or its subject replaced by a strictly
  weaker one (`== 1` → truthy; `toEqual` → `toBeTruthy`; comparison
  loosened), or a behavioural assertion replaced by a structural one
  (`assert "field" in body` where before it asserted the field's *value*).
- `structural_only`: identical inventories; diff touches only comments,
  docstrings, formatting, or non-assertion lines.
New test ids → `added_scenario`. Removed test ids → `weakened`.

Result carries the per-test verdicts and the *first* weakening found with
line numbers. Overall = `weakened` if any test weakened, else the
strongest of the others.

### 3. `risk.py verify` uses it

- `proof_amended.direction: strengthened` is accepted only if
  `classify_amendment` returns `strengthened_assertion`, `added_scenario`,
  or `narrowed_expectation` for every touched test and no `weakened`.
- A `weakened` result is refused with the exact assertion before/after and
  line numbers — **still refused**, not "declarable". Weakening requires the
  claim to be re-proposed (new evidence row, `proof_amended` absent, the old
  row moved to `accepted-risk` with an owner) — that is the approval gate.
- `structural_only` needs no `proof_amended` at all: verify stops
  demanding a declaration for a comment edit (today it does — a real
  friction the review names).
- `count_assertions` / `amendment_is_consistent_with_diff` are deleted;
  their tests migrate to the inventory.

### 4. Documentation

`RISK-SCHEMA.yaml` `proof_amended` comment: the five classes and which are
accepted. `docs/harness-design.md` D2 entry → resolved.

## Tests — RED first, own commit

`tests/harness/test_assertion_inventory.py` (new): Python and TS
inventories on fixtures — several expects on one line, multi-line chains,
`.not.`, `pytest.raises`, assertions in helpers (attributed to the caller?
No — attributed to the helper; document), skipped blocks excluded.
`tests/harness/test_amendment_classifier.py` (new): one case per class per
language; the "structural replaces behavioural" case explicitly; the
"delete one, add unrelated `assert True`" case → weakened.
`tests/harness/test_risk_proof_amendment.py` (extend): structural-only edit
needs no declaration; weakened refused with line numbers.

## Commits

1. `harness(fix10): RED — assertion inventory and amendment classification`
2. `harness(fix10): GREEN — _assertions, classify_amendment, verify uses it`

No gate runs. Report counts, mypy, shas, files.

## Non-goals

Semantic equivalence of arbitrary expressions; a real TS parser dependency
(revisit if the tokenizer proves insufficient — say so in the report).
