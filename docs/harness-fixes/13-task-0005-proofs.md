# Fix 13 — Attach real proofs to TASK-0005's risk claims

Closes the "13 claims `proof: null`" residual. Depends on fix 05 (runner
honours `::nodeid`/`::title`, narrowness rule) and fix 10 (amendment
classifier), so it runs after both.

## Problem (as it is at HEAD)

`.harness/tasks/TASK-0005.risk.yaml` has two surfaces with 13 blocking
claims, every one `proof: null` — written before the code existed, and
never re-attached because `risk.py verify` could not run browser proofs
(D1) and the ancestry rule refused (D2). Both are fixed; the claims are
still unproven on record while the task is `verified`.

## Design — attach, verify, no new tests unless a claim has none

For each claim, Sonnet maps it to the **narrowest existing** test that
proves it (node id / title), e.g.:

| claim (abridged) | proof |
|---|---|
| no-params caller gets frozen contract | `tests/api/test_agents_pagination.py::test_omitting_the_parameters_preserves_the_frozen_unpaginated_contract` |
| limit/offset receives page + total | `::test_total_reports_the_full_count_not_the_page_size` |
| viewer 200 on both paths | `::test_the_first_page_holds...` — if no single test covers viewer on both, **write one** |
| require_membership gates paginated path | existing authz invariant node or a new api test |
| concurrent insert between pages (interleaving) | `e2e/tests/agents-pagination.spec.ts::paging through the list reaches every agent this test created, exactly once` — check whether the spec truly interleaves; if not, the claim's `kind: interleaving` is wrong for that proof — write the interleaving api test instead |
| missing cookie 401 both paths | new or existing api test |
| viewer can page via UI | `e2e/tests/agents-pagination.spec.ts::a newly created agent is visible on the default page...` |
| teardown deletes exactly owned rows | `e2e/tests/fixture-disposal.spec.ts::and is gone from the API once that test has ended` |
| concurrent-worker in-flight rows untouched (interleaving) | needs a real proof: two workers, one disposing while the other creates — a Playwright serial spec with two `agents` fixtures, or an api-level test against the disposal SQL with concurrent inserts |
| seeded row never deleted | `tests/invariants/test_e2e_fixture_disposal.py::test_the_fixture_refuses_to_delete_the_seeded_agents` (static) + a runtime test that calls `disposeOwnedAgents` with a protected id and asserts the row survives |
| class-level guard forbids creation outside fixture | `::test_no_spec_creates_an_agent_outside_the_owning_fixture` |
| teardown during another worker's create | same as the in-flight claim above |
| DATABASE_URL missing → fixture fails closed | `::test_a_preflight_refuses_to_run_the_suite_without_a_reachable_database` + runtime: run `global-setup.ts` with an unreachable DSN and assert it throws |

Rules:
- `kind` must agree with the runner (fix 05's `kind_matches_proof`).
- A claim with no adequate existing proof gets a **new test** — RED first
  (it must fail against a deliberately broken condition or be shown to
  fail if the behaviour were absent — for a guard test, the RED is the
  temp-fixture violation case).
- Then `python3 -m tools.harness.risk verify TASK-0005` must pass every
  blocking claim (`verified_sha` stamped). The ancestry warning for proofs
  that predate `commits[0]` is expected (Step 0 was TDD) and is reported,
  not suppressed.
- The risk file's header comment ("Every evidence row is honestly `proof:
  null`") is updated to say when and how they were attached.

## Commits

1. `harness(fix13): RED — proofs for TASK-0005 claims lacking one`
   (only if new tests are needed; otherwise skip and say so)
2. `harness(fix13): GREEN — TASK-0005 risk claims attached and verified`
   — includes the `.risk.yaml` edit (a forbidden-probe path → non-
   attestation commit; expected).

Report: the full claim→proof table as landed, verify output summary, new
tests written, counts, mypy, shas.

## Non-goals

Re-litigating Step 0 decisions (DEC-0005-*); adding claims.
