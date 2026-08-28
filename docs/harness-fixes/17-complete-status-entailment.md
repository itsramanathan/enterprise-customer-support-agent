# Fix 17 — `complete` is entailment-checked like `verified`

Status: LANDED 2026-08-28 (RED `e691f81`, GREEN `fccd49c` — commit subjects
mistakenly say `fix16-U1`; they are this fix).

## Defect (observed, not hypothesised)

During the Phase 2 defect-batch re-gate, a script promoted TASK-0006..0009 to
`status: complete` unconditionally after running their gates. TASK-0007's
`browser_qa` had recorded `status: fail`. `python3 -m tools.harness.check`
reported **0 blocking findings**.

`check_status_gate_entailment` (`tools/harness/check.py`) skipped every task
whose status was not exactly `"verified"`. Its docstring deferred `complete`
to "M6 (retrieve.py --reconcile)", a deferral that outlived M6 by weeks.
SCHEMA.yaml has always said `complete` requires everything `verified`
requires plus a `reconciliation` block.

## Class

A status vocabulary with a strict-superset relationship (`complete ⊇ verified`)
enforced for the subset only. Any later status added "above" `verified` would
inherit the same hole.

## Fix

- `complete` runs the same `REQUIRED_GATES` provenance loop as `verified`
  (finding `entailment.complete`) and additionally requires a non-empty
  `reconciliation` mapping (finding `entailment.complete_reconciliation`).
- `gated` stays the honest intermediate state (no finding).
- Sibling sweep: `check_commit_anchors` already treated both statuses
  together; gate.py/review.py/retrieve.py/risk.py have no `== "verified"`
  branches.

## What it caught immediately

TASK-0006 had no `reconciliation` block at all — `retrieve reconcile` had
crashed on it (see fix 18-B) and the missing write went unnoticed because
nothing checked `complete`.

## Process lesson (recorded in the ledger and memory)

Never promote a status from a script unconditionally; promote only on the
gate's own exit status, and let check.py be the net, not the mechanism.
