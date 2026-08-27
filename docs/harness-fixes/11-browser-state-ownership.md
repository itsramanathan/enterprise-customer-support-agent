# Fix 11 — Every browser run owns its state; seed dependence is declared

Closes review point #5 (the valid part) and the interrupted-run leak.

## Problem (as it is at HEAD)

Step 0 gave each spec fixture-owned rows (`e2e/fixtures.ts`) and gate.py
records row counts before/after. Two gaps remain:

1. **Silent seed dependence.** `e2e/tests/helpers.ts:11,16` hard-code
   `SEEDED_AGENT_ID` (`…0002`) and `OTHER_AGENT_ID` (`…0004`);
   `config-versioning.spec.ts` and `cross-tenant.spec.ts` import them, and
   `adversarial-publish.spec.ts` relies on a seeded archived agent. Nothing
   asserts those rows exist in the state the spec assumes, so a drifted
   seed (renamed, archived, deleted) fails somewhere inside the test with
   an unrelated-looking error — or worse, passes vacuously.
2. **Interrupted runs leak.** A killed Playwright run never reaches the
   fixture's teardown; its created agents stay. Seen live in Step 0 (3
   leaked rows, found by hand).

The seeds themselves are the owner's protected baseline (`PROTECTED_AGENT_
IDS`) and stay.

## Design

### 1. Per-run namespace

`e2e/fixtures.ts`: `RUN_ID = process.env.E2E_RUN_ID ?? <8-hex random at
worker start>`; every agent the fixture creates is named
`e2e-${RUN_ID}-<spec-local-name>`. The `agents` fixture exposes `runId` and
`name(local)`; specs stop inventing names. A universal test
(`tests/invariants/test_e2e_fixture_disposal.py`, extend) asserts no spec
passes a literal name to the create path.

### 2. Declared seed dependence

Fixture option `requiresSeed: Array<{id, name?, status?}>` set per spec via
`test.use({ requiresSeed: [...] })`. In the fixture's setup, before the
test body, query each declared row via the API (`GET /agents/{id}`) and
assert the declared fields match; on mismatch fail **there** with a
message naming the seed, the expected state, and the actual state. A spec
that references `SEEDED_AGENT_ID`/`OTHER_AGENT_ID` without declaring it
fails the universal test above (AST/regex over spec imports vs `test.use`).
`helpers.ts`'s constants move into `fixtures.ts` as `SEEDS` (single owner)
and `helpers.ts` re-exports them for now.

### 3. Global teardown sweeps this run only

`e2e/global-teardown.ts` (new, wired in `playwright.config.ts`): deletes
`agents WHERE name LIKE 'e2e-${RUN_ID}-%' AND id <> ALL(PROTECTED)`, logs
the count. Because fixtures already dispose, the normal-case count is 0 —
a non-zero count is printed loudly as "leak recovered". It also **reports,
without deleting**, rows matching `e2e-%` from *other* run ids with their
`created_at` — those may belong to a concurrent run; a sweep option
`E2E_SWEEP_STALE_HOURS=<n>` deletes only those older than n hours when set
explicitly.

Interrupted-run recovery: the next run's `global-setup.ts` prints the
same stale report at start, so the leak is visible before it can affect
the run.

### 4. Conditions record the fingerprint

`gate.py` `observe_conditions` (after fix 08) already records the DB
fingerprint; add the `E2E_RUN_ID` used (gate.py sets it explicitly when
launching Playwright so the two agree) and the API base URL.

### 5. Documentation

`docs/harness-design.md` browser-QA section: namespace, declared seeds,
sweep rules. `.env.example`: `E2E_RUN_ID` (optional), `E2E_SWEEP_STALE_HOURS`.

## Tests — RED first, own commit

Python universal tests (`tests/invariants/test_e2e_fixture_disposal.py`,
extend): every spec importing a seed constant declares `requiresSeed`; no
literal agent names at create sites; `global-teardown.ts` exists and is
wired; teardown SQL excludes protected ids and is scoped by run id.

Playwright (`e2e/tests/seed-dependence.spec.ts`, new, serial): declares a
seed with a deliberately wrong `status` → the fixture fails before the body
runs, with the naming message (assert via `test.fail()`-free approach: run
the expectation inside the fixture and catch in the test using a wrapper
fixture, or use a Playwright `test.step` that asserts the thrown message —
no `.skip`/`.fixme`). Namespace test: created agent's name starts with
`e2e-<runId>-`. Sweep test: create an agent, do NOT register it with the
fixture (simulate interruption via a raw API call), run the teardown
function directly in-process, assert it is gone and the count printed is 1.

## Commits

1. `harness(fix11): RED — run namespace, declared seeds, interrupted-run sweep`
2. `harness(fix11): GREEN — fixtures own naming, requiresSeed, global-teardown`

Playwright tests run against the live compose stack (`docker compose up -d
--build` first — images are baked). Report row counts before/after the
run, counts, mypy, shas, files. No gate runs.

## Non-goals

Removing the protected seeds; DB-level snapshot/restore.
