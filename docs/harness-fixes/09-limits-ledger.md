# Fix 09 — Known limitations have a recorded disposition and never go quiet

Closes review point #15. Retires `docs/harness-defects-2026-08-26.md` as the
source of truth for what is still open — prose does not block anything.

## Problem (as it is at HEAD)

`.harness/sanctioned-exceptions.yaml` can only hold entries bound to a
currently-raised finding (`check_id` + `record` + `owner`); a dead entry
blocks. That is right for findings. But the harness's *known limits* — the
interrupted-run leak, two-expects-per-line undercount, TASK-0005's
`proof: null` claims, D4, D7 — live only in a markdown file and appear in
no tool output. Nothing expires them; nothing ties them to a phase.

## Design — one disposition file, two kinds of entry

`.harness/sanctioned-exceptions.yaml` becomes the disposition ledger:

```yaml
version: 2
exceptions:        # unchanged semantics: bound to a raised finding, dies with it
  - check_id: ...
    record: ...
    owner: ...
    disposition: ...          # NEW, required — same vocabulary as below
limitations:       # NEW: known limits not bound to a finding
  - id: LIM-0001
    title: "interrupted Playwright run leaks created agents"
    owner: repo-owner
    disposition:
      kind: fixed_by           # blocking_now | before_phase | deferred_until | accepted | fixed_by
      fix: "docs/harness-fixes/11-browser-state-ownership.md"
    regression_check: null     # required once kind == fixed (a test node id)
    recorded_at: "2026-08-27"
```

Disposition vocabulary (exactly one `kind` each):

| kind | fields | check.py behaviour |
|---|---|---|
| `blocking_now` | — | blocking finding `limitation.blocking` every run |
| `before_phase` | `phase: N` | warn until `kickoff.yaml`'s current phase ≥ N, then blocking |
| `deferred_until` | `date: YYYY-MM-DD` | warn until date passes (compared to `git log -1 --format=%cs HEAD`, not wall clock — deterministic), then blocking |
| `accepted` | `reason`, `review_by: date` | warn; blocking after `review_by` |
| `fixed_by` | `fix: <doc path>` | warn until `regression_check` is set and collects; then the entry must be removed → `limitation.stale_fixed` blocking if it lingers |

Rules:
- `check.py` prints every limitation every run (`[WARN] limitation.open
  LIM-NNNN <title> (<kind>…)`) — they cannot disappear because unrelated
  gates pass.
- An `exceptions` entry now also requires `disposition`; `version: 1` files
  are refused (`sanctioned.version`, blocking) so the migration is explicit.
- Malformed entry → blocking `limitation.malformed` naming id and field.
- `regression_check` on a `fixed_by` entry must resolve through fix 05's
  `run_proof(require_narrow=True)`.

### Small checks bundled with this fix

- `record.id_mismatch` (blocking): a ledger record's `id:` must equal its
  filename stem (tasks, invariants, experiences). Confirmed missing during
  fix 06b, which made the filename the source of truth for task lookup.
- Also seed as limitations (from earlier fixes): gate.py execution paths
  hardcoded to `REPO_ROOT` (fix 03b); bare-command proofs (e.g. `mypy src`)
  have no runner since `_run_generic` was removed (fix 05); `docs/harness-
  design.md` §10 defect table needs a pass (D4 closed by fix 05).

### Seed the ledger honestly

Known seed from fix 02b: `LIM-provider-stubs` — 23 discovered `Class ->
Port` adapter pairs are unreachable from `create_app()` and covered by no
invariant (INV-PROVIDER-0001 covers only the reachable set and pins it to
exactly `{SeededIdentityProvider -> IdentityProvider}`). Disposition
`before_phase: 3`, owner repo-owner, listing the 23 identifiers so wiring
one is a visible event, not a silent absorption.

Sonnet populates `limitations:` from the current open list — `docs/harness-
defects-2026-08-26.md` (D4, D7 if not yet landed), the residuals recorded in
`docs/harness-review-assessment-2026-08-26.md`, and the fix-02 sanctioned
entries for blueprint stubs (those stay under `exceptions` with `disposition:
before_phase: 3`). Each gets `fixed_by` pointing at the fix design that
closes it, or `before_phase`/`accepted` with a real reason. Nothing is
`accepted` without an owner sentence.

The defects doc gets a header line: "Historical. Open items are tracked in
`.harness/sanctioned-exceptions.yaml`; `check.py` prints them."

### Documentation

`docs/harness-design.md`: "Limits ledger" section with the table.
`IMPLEMENTATION_LOOP.md`: closing a fix = set `regression_check`, run
check, remove the entry.

## Tests — RED first, own commit

`tests/harness/test_limits_ledger.py` (new): temp harness cases for each
kind and each transition (phase reached, date passed, review_by passed,
fixed_by with/without regression_check, stale fixed), `version: 1` refused,
malformed entry, and "every limitation appears in output even when zero
other findings". Real-ledger test: current file loads, every entry has an
owner and a valid disposition, no `blocking_now` (or the report names it).

## Commits

1. `harness(fix09): RED — limits ledger dispositions, expiry, visibility`
2. `harness(fix09): GREEN — sanctioned-exceptions v2, limitations seeded, check prints them`

No gate runs. Report the seeded entries verbatim, counts, mypy, shas.

## Non-goals

Auto-closing entries; per-task limitations.
