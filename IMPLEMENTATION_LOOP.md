# Implementation Loop (Phase 2 — harness-enforced, current)

This is the operative loop for landing a task in this repository today: a
FastAPI + Postgres backend under `src/enterprise_support_agent/`, a Next.js
frontend under `frontend/`, and a git-ledger harness under `.harness/` and
`tools/harness/` that validates the ledger mechanically. It supersedes the
TypeScript-blueprint-era `IMPLEMENTATION_LOOP.md` (moved to
`tmp/typescript-era/IMPLEMENTATION_LOOP.md`), which described a different,
now-abandoned architecture (`src/contracts/*.ts`, `src/modules/`) that this
repo pivoted away from. See `docs/harness-fix-plan.md` for the design
rationale behind each tool named below.

## The loop, one task at a time

1. **Propose.** Create `.harness/tasks/TASK-NNNN.yaml` per
   `.harness/tasks/SCHEMA.yaml` — `status: proposed`, `user_outcome` stated
   in terms a person can do in the browser, `predicted_files` filled before
   any code exists, `contracts_touched` named.
2. **Retrieve.** `tools/harness/retrieve.py` fills `retrieval:` with the
   experiences/invariants/skills judged relevant to `predicted_files` (all
   `severity: critical` invariants print unconditionally regardless of
   match — see `.harness/learned/README.md`).
3. **Risk (from the next task after M5 lands).** `tools/harness/risk.py`
   lints `TASK-NNNN.risk.yaml` per `.harness/tasks/RISK-SCHEMA.yaml` —
   claims, evidence, maturity — before any implementation commit.
4. **RED, then GREEN, separate commits.** Write the failing test first,
   commit it; then the fix, its own commit. `status: in-progress`, `agent`
   and `worktree` set. Pathspec-scoped commits only
   (`git commit -- <owned paths>`), per unit ownership boundaries when
   working alongside other agents.
5. **Developer loop gate.** `tools/harness/gate.py` runs the local
   commands (pytest / mypy / eslint / tsc / vitest — see the root and
   `frontend/` toolchains below) and writes `gates.developer_loop` with
   full provenance (`base_sha`, `head_sha`, `tree_clean`, `command`,
   `evidence`, `evidence_digest`, `ran_at`). Fails closed: pending/skipped
   is not a pass.
6. **Agentic review.** `tools/harness/review.py TASK-NNNN --verdict
   pass|fail --range A..B --reviewer <id>` is the sole writer of
   `gates.agentic_loop`. It refuses a reviewer id equal to the task's
   `agent` (implementer ≠ reviewer) and refuses a dirty tree; it computes
   `diff_sha256` over the stated commit range itself.
7. **Browser QA.** Whenever `user_outcome` is browser-observable (almost
   always), a real Playwright run against the live service writes
   `gates.browser_qa` with the same provenance shape.
8. **Reconcile.** At completion, `python3 -m tools.harness.retrieve
   reconcile TASK-NNNN --range BASE..HEAD` diffs `predicted_files` against
   `git diff --name-only` over the task's `commits`, writes
   `reconciliation:`, and re-runs retrieval over any
   unpredicted files. Human-authored comments in ledger records survive
   every tool write (fix 07) — put decisions in comments, they are kept.
9. **Status is derived, never hand-set.** `verified` requires every
   required gate to be a provenance-complete `pass` at the task's current
   `head_sha`; `gated` is the honest state when gates ran but that isn't
   true yet; `complete` additionally requires the reconciliation block.
   `tools/harness/check.py` (M1) enforces this — see SCHEMA.yaml's
   status-gate entailment rule — and exits nonzero on a record that
   violates it.
10. **Learn.** New experiences/invariants/skill updates go under
    `.harness/learned/`, each carrying the applicability fields
    (`preconditions`, `not_applicable_when`, `expires_when`,
    `last_verified_sha`, `risk_tags`) documented in
    `.harness/learned/README.md` — a record with no expiry condition is a
    signal the rule is underspecified, not a field to skip. A KNOWN
    limitation you accepted rather than fixed goes in
    `.harness/sanctioned-exceptions.yaml`'s `limitations:` list instead
    (fix 09) — closing one later means setting its `regression_check`,
    running `check.py`, and removing the entry once it reports
    `limitation.stale_fixed`, not editing prose in a doc nothing reads.

## Instrumentation that's easy to miss because it's cross-cutting

- If your task introduces a new component shape — a background job, a
  scheduled task, a queue consumer, a state-machine enum, a provenance
  flow, or anything else in `tests/invariants/_discovery.py`'s
  `CANONICAL_CATEGORIES` registry — flip that category's `present` to
  `true` in `.harness/learned/repo-model/index.yaml`'s
  `discovery_categories` block and add or extend a covering invariant
  (`covers: [<category>]`) BEFORE this task's gates run. `check.py` fails
  closed if you don't: `discovery.uncovered_category` for a present
  category nobody proves anything about, and
  `test_discovery_matches_declaration.py` fails on its own the moment your
  code lands, independent of whether you remembered to update the
  declaration. See `docs/harness-design.md`'s "Discovery categories"
  section (fix 02).
- Every mutating route writes exactly one audit event in the same
  transaction as the mutation (`adapters/governance/audit.py`); enforced
  universally by `tests/invariants/test_mutating_routes_audited.py` (I6),
  not by per-route review.
- Every workspace-scoped route resolves membership before its handler
  runs; enforced universally by `tests/invariants/test_route_authz.py`
  (I1).

## Commands this loop actually runs

```bash
# backend (repo root)
pytest -q                    # tests/
mypy src                     # static typecheck
python3 -m tools.harness.check    # ledger validator (M1)

# frontend/
npm run lint
npm run typecheck
npm run test

# e2e/ (Playwright, against the live compose stack)
npx playwright test
```

## Relationship to the other loop document

`HARNESSED_LOOP.md` (repo root) is the 12-step **design** loop that
produced the 36 ADRs during the earlier architecture-blueprint phase. It is
historical — re-enter it only when designing a genuinely new capability
from scratch, not for implementation work, which follows this document
instead.
