# Fix 12 — Harness tests verify behaviour through public interfaces

Closes review point #11. Structural (grep/AST-over-source) tests stay as
*supporting* evidence; each behavioural guarantee gets a test that
exercises it.

## Problem (as it is at HEAD)

Several harness/invariant tests prove a property by searching source text:
`'"../.env"' in config` (`tests/invariants/test_e2e_fixture_disposal.py`),
fixture-registration string checks, `tree_clean`/`conditions`/`expires`
field presence. A keyword reorder, a rename, or a field that exists but is
never read passes them. Fix 01's first review already hit this class (a
regex guard defeated by keyword reorder → replaced by AST). The remaining
instances are enumerated by Sonnet at RED time — the rule below is what
matters.

## Design — the rule, and the inventory

### 1. Rule (documented in `docs/harness-design.md`, enforced by a test)

A test under `tests/harness/` or `tests/invariants/` whose only assertions
are over source text (`read_text()` + `in`/regex) must be paired with a
behavioural test of the same guarantee, **or** carry a docstring line
`structural-only: <why no runtime path exists>`. Enforcement:
`tests/harness/test_structural_tests_are_paired.py` — AST over the two
test directories; a test function is "structural" if every `assert` in it
references a name bound from `read_text`/`Path.read`/`re.search` over a
repo file; it must either share a module with a non-structural test whose
name contains the same subject token, or have the marker. Fails closed on
an unmarked structural-only test.

### 2. Behavioural tests to add (the review's list, mapped to this repo)

| guarantee | behavioural test |
|---|---|
| CLI commands parse as documented | fix 06's subprocess tests (already) |
| status transitions (`verified` requires fresh gates) | build a temp harness where a task is `verified` at C1, commit `src/x.py` at C2, run `check.run_all` → `entailment.verified` finding; commit only a dream doc → no finding |
| dirty/clean tree | temp git repo: run `gate._write_results` with an untracked file → `tree_clean: false`; with only the task's own record dirty → `true` |
| proof amendments | run `risk.py verify` on a temp risk file across two commits (fix 10 does this) |
| missing conditions | `gate.run_browser_qa` with an unreachable DSN → status `fail`, reason `conditions_unobserved` (fix 05's code) |
| expiry | fix 09's ledger tests already exercise date/phase transitions |
| `.env` is read by the e2e config | spawn `node -e 'require("./playwright.config.ts")'`-style check is fragile; instead: run `npx playwright test --list` in a temp copy of `e2e/` with a `.env` setting `E2E_BASE_URL` and assert the printed config `baseURL` reflects it (Playwright prints config with `--list --reporter=json`); keep the string check as supporting |
| fixture registers disposal | fix 11's serial spec (`fixture-disposal.spec.ts`) already proves it at runtime; mark the string test as supporting |

### 3. Conversion

Each existing structural test either gains its behavioural sibling (same
module) or the `structural-only:` marker with a real reason. No test is
deleted. Sonnet lists every test it classified as structural and what it
did with each.

## Tests — RED first, own commit

RED = the pairing-enforcement test (fails on today's unmarked structural
tests) + the behavioural siblings written to fail against a deliberately
broken temp fixture… no — the siblings test *existing correct behaviour*,
so they are green on arrival; the honest RED is the enforcement test
alone. State this in the RED commit message body.

## Commits

1. `harness(fix12): RED — structural tests must be paired with behavioural ones`
2. `harness(fix12): GREEN — behavioural siblings added, structural-only markers where justified`

No gate runs. Report the classification table, counts, mypy, shas.

## Non-goals

Rewriting invariant discovery (`_discovery.py` is AST over *product* code,
which is the correct tool for a universal invariant — not in scope).
