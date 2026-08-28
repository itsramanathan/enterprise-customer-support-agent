# Fix 18 — browser failure artifacts survive; reconcile fails legibly

Status: LANDED 2026-08-28 — 18-A RED `c1de0e8` / GREEN `523a610`; 18-B RED
`2ca478a` / GREEN `ca51687`. Reviewer re-ran: 634 harness tests, mypy clean,
both REDs red at their parents. Side effects accepted: `_truncate` keeps
head+tail (developer_loop inherits it), `_store.write_text_atomic` added so
the evidence file write satisfies the atomic-writes rule, `.harness/evidence/`
gitignored at the root.

## 18-A Defect

TASK-0007's `browser_qa` gate failed once: one spec threw in 322 ms, before
any waiting assertion. The gate recorded only the first ~4 KB of Playwright
output (the list-reporter lines), and `e2e/test-results/` — where
`retain-on-failure` traces land — was overwritten by the next run. The
failure text never existed anywhere durable. Nine subsequent full-suite
runs passed. The event is recorded as
`LIM-e2e-builder-journey-flake-2026-08-28`; it cannot be root-caused
because the harness discarded its only evidence.

### Class

Evidence writers that truncate at the head and keep nothing on disk: a
failure's diagnostic lives at the *tail* of a runner's output and in files
the next run deletes.

### Fix

On `browser_qa` failure, `gate.py` copies full stdout+stderr and the whole
`e2e/test-results/` tree to a gitignored `.harness/evidence/<task>-<run_id>/`
and records `evidence_artifacts: {path, sha256_of_stdout, file_count}` in
the gate block (SCHEMA.yaml gains the optional key). Evidence truncation
keeps head **and** tail. A pass copies nothing. `tree_clean` is unaffected
because the directory is ignored.

## 18-B Defect

`retrieve reconcile TASK-0006 --range …` crashed with
`TypeError: cannot use 'ruamel.yaml.comments.CommentedMap' as a set element`
because a `contracts_touched` entry written as prose containing `: ` was
parsed as a mapping. The reconciliation block was silently never written;
fix 17 is what surfaced the absence.

### Class

A ledger field whose shape is assumed (list of strings) but never linted;
a tool that dies with a traceback instead of naming the record, field and
element.

### Fix

`check.py` schema conformance lints `contracts_touched` as a list of
strings (finding code per the implementation); `reconcile` refuses with a
named error instead of a traceback.

## Acceptance (what the reviewer re-runs)

`pytest -q tests/harness`, `mypy src tools/harness tests`, RED commits red
at their parents, a stubbed failing browser gate leaves the evidence
directory with stdout + copied test-results and the block fields, a
passing one leaves nothing, and a scratch task with a mapping in
`contracts_touched` makes both `check` and `reconcile` fail legibly.
