# Harness defects found during TASK-0005 (Step 0 hardening)

**Historical.** Open items are tracked in
`.harness/sanctioned-exceptions.yaml`; `check.py` prints them every run
(fix 09, `docs/harness-fixes/09-limits-ledger.md`). This document's prose
does not block anything — a defect resolved below with a "Fixed" note is
resolved; anything genuinely still open lives as a `limitations:` entry
with a real disposition, not as unmonitored text here.

Found 2026-08-26 while landing TASK-0005 against HEAD `8e864c5..`. Each was
confirmed by reading the tool's source, not inferred from a failure message.
Routed here rather than worked around, because every one of them is the kind of
thing that will recur in Phase 2 at higher volume.

Ordered by how much they block work.

---

## D1 — `risk.py verify` runs every proof through pytest, so browser proofs cannot exist

`tools/harness/risk.py:381-385`:

```python
def _collects_and_passes(proof: str, repo_root: Path) -> tuple[bool, str]:
    rc, out = _run([sys.executable, "-m", "pytest", "--collect-only", "-q", proof], repo_root)
    ...
    rc, out = _run([sys.executable, "-m", "pytest", "-q", proof], repo_root)
```

The proof runner is unconditionally pytest. It never consults the claim's
declared `kind`.

**Consequence.** `RISK-SCHEMA.yaml` offers `kind: browser`, and
`IMPLEMENTATION_LOOP.md` step 7 makes a real Playwright run part of the loop —
but a `.ts` proof path can never pass, because pytest cannot collect it. Any
claim whose only honest proof is a browser spec is permanently unprovable
through this tool.

This bit TASK-0005 precisely where the evidence is strongest. The disposal
proof is `e2e/tests/fixture-disposal.spec.ts` (an agent is created, and is 404
once the owning test ends), and the anti-leak proof is a full-suite run against
an accumulated 62-row table showing 62 agents before and 62 after. Neither can
be attached to the claims they demonstrate.

**Why it matters beyond this task.** Phase 2's DoD claims 1-3
(`docs/phase2-plan.md`) are browser-observable by construction. If the tool
cannot accept browser proofs, those claims will each arrive at the same dead
end, and the pressure will be to relabel them as something pytest can run —
which would mean the label stops describing the evidence.

**Shape of a fix.** Dispatch on `kind`: pytest for `api`/`static`, the
Playwright runner for `browser`, and keep the same collect-then-run structure so
the liveness property ("collects at least one test, and passes") still holds.
Note `npx playwright test --list` reports `Total: 0 tests in 0 files` for the
whole suite when any one spec fails to import, so the collect step needs to
distinguish "this proof collects nothing" from "the suite is broken" — see D4.

---

## D2 — the mutation-surface rule cannot distinguish correcting a test from weakening one

`tools/harness/risk.py:538-544`:

```python
touching = _commits_touching(proof_path, task_commits, repo_root)
if len(touching) > 1:
    result.errors.append(... "the proof is itself a mutation surface")
    result.ok = False
```

A proof file touched by more than one of the task's own commits is a hard
error.

**The intent is right** — a proof edited until it agrees with the outcome is
not a proof. **The rule as written cannot see intent**, only commit count, and
the two cases it conflates are opposites:

- weakening a test after seeing it fail (what the rule exists to stop), and
- *strengthening* one after seeing it pass for the wrong reason.

TASK-0005 did the second, twice, and both corrections are the most valuable
work in the task:

1. `test_the_suite_reads_the_same_env_file_docker_compose_does` first asserted
   the substring `".env"`, which passed instantly and vacuously — `process.env.CI`
   already contains it. Tightened to the repo-root path literal (commit
   `a40ec68`).
2. `agents-pagination.spec.ts` pinned an absolute row count while
   `fullyParallel` workers mutate the table, and had a path where it owned zero
   agents and asserted over an empty set. Both fixed in `bf597a4`.

Under this rule, a task is rewarded for getting its tests right first time and
punished for noticing they were wrong. The only ways to satisfy it are to write
perfect tests, or to not record the correction — and the second is exactly the
history-tidying the harness exists to prevent.

**Shape of a fix.** Options, roughly in order of preference: compare the proof's
*assertion count or content* across the touching commits rather than counting
commits; or allow multiple touches while the task is `in-progress` and pin only
at gate time; or require a one-line justification field on the claim when a
proof was touched more than once, so the reason is on the record instead of the
edit being silently forbidden.

---

## D3 — `retrieve.py TASK-NNNN`, the documented invocation, cannot parse

`tools/harness/retrieve.py`'s own docstring says:

```
python3 -m tools.harness.retrieve TASK-0002
```

Running it:

```
error: argument command: invalid choice: 'TASK-0005' (choose from 'reconcile')
```

Argparse gives the positional to the `reconcile` subparser, so a task id is
read as a subcommand name. `--files <paths>` works and is the practical
equivalent.

Small, but it means step 2 of `IMPLEMENTATION_LOOP.md` cannot be performed as
written, and anyone following the loop hits it immediately.

---

## D4 — one unresolvable import zeroes suite-wide proof liveness

Not a defect in the checker so much as a sharp edge worth recording, because it
cost a real debugging cycle.

`check.py` proves an invariant's test still collects by running
`cd e2e && npx playwright test --list`. Playwright reports `Total: 0 tests in 0
files` for the **entire suite** when a single spec fails to import. A first-draft
RED spec that imported a not-yet-written module therefore made `check.py` report
`INV-QA-0002: proof.command collects 0 tests` — which reads as "the invariant's
proof is broken" when the truth was "one unrelated file has a bad import".

The lesson is now encoded in `tests/invariants/test_e2e_fixture_disposal.py`
and in the RED spec's own comment: a red test must fail *inside a test body*,
never at module resolution. Worth stating in `.harness/learned/` too, since it
is not discoverable from the error message.

---

## D5 — gate evidence depends on an environment variable no repo file records

`gate.py` correctly treats a `SKIPPED-BLOCKING` infra test as a gate failure —
an untested claim is not a passing gate. But `api/config.py`'s default DSN is
`localhost:5432`, and on a machine where something else owns 5432 (as here,
where compose publishes on 55432), all 10 infra tests in
`tests/api/test_infra_semantics.py` take the skip path. The gate then fails for
an environmental reason with no on-disk record of the correct value.

Half-fixed in TASK-0005: `e2e/playwright.config.ts` now loads the repo-root
`.env`, and `.env.example` documents `POSTGRES_PORT`, so the browser side is
self-configuring. The Python side, at the time this was written, still read
`DATABASE_URL` only, so `pytest` and `gate.py` needed it supplied by hand —
deliberately left alone then, since it touched shared test infrastructure
beyond TASK-0005's scope and belonged in a task of its own rather than riding
along in this one.

For the record, with `DATABASE_URL` pointed at the real database the infra
tests do pass: 371 passed, 0 skipped.

**Fixed (fix 08, `docs/harness-fixes/08-config-resolver.md`):** that task
of its own. `Settings` (`api/config.py`) is now the one place the endpoint
is resolved — constructor argument, then process environment, then the
same repo-root `.env` the browser side already read, then compose
defaults — and `gate.py`/`tests/api/conftest.py` resolve through it rather
than each carrying their own copy. With the compose stack up, no
`DATABASE_URL` exported, and `.env` carrying `POSTGRES_PORT=55432`:
`pytest tests/api -q` → 124 passed, 0 skipped (previously 10
SKIPPED-BLOCKING in this exact scenario). See `docs/harness-design.md`
§9a for the full precedence order.

---

## D6 — gate staleness has a half-life of one commit

Every gate on every prior task is invalidated by any subsequent non-ledger
commit: `check.py` reports `gate.unprovenanced_pass ... not reachable through
task-ledger-only commits`. At HEAD that was six findings across TASK-0001 and
TASK-0002, which failed
`tests/harness/test_check.py::test_check_against_real_repo_produces_no_findings_beyond_sanctioned_exceptions`,
which in turn failed TASK-0005's own `developer_loop` — a task's gate failing
because of two older tasks' records.

The rule is defensible in isolation: evidence bound to a commit genuinely does
stop describing a later commit. The cost is that it scales badly. `docs/phase2-plan.md`
§6.1 already flags the harness straining here, and the precedent in the git log
(`harness(gates): TASK-000N post-convergence (ledger-only)`) is to re-run every
prior task's gates — including browser QA — after each merge. Across Phase 2's
slices that is a large and growing tax on work that has not changed.

### D6a — and "re-run the gates" is not what it sounds like

`review.py` refuses any range that does not end at the current HEAD:

```
refuse: range '37f2bc6..70d9acd' ends at 70d9acd..., but current HEAD is f594328...
```

The constraint is sound in isolation — a verdict bound to a range that stops
short of HEAD says nothing about the commits after it. The consequence is not:
there is **no way to record "this old task's verdict still holds"**. Re-stamping
TASK-0001's agentic gate requires a verdict labelled over `37f2bc6..HEAD`,
which includes the whole of TASK-0002 and TASK-0005. The tool can only express
"someone reviewed everything from there to here".

So the two gates a script can re-run cheaply (developer_loop, browser_qa) are
not the expensive part. The expensive part is that every prior task's *human*
verdict must be re-issued over an ever-growing range, and the honest way to do
that gets more costly with every commit — while the thing being certified has
not changed at all.

The reviewer re-reviewing TASK-0002 here reached the right method independently
and said so plainly: isolate the delta since the last recorded state, confirm
the task's own `predicted_files` are byte-identical (they were), and diff only
the methods that did change. That is a better use of review effort than
re-reading 230 unchanged commits — and the harness has nowhere to put it,
because its only vocabulary is a commit range ending at HEAD.

A fix would need a way to say "verdict V still applies, because the delta since
it does not touch this task's surfaces" — an explicit re-affirmation carrying
the delta it was checked against, rather than a fresh verdict over a range
nobody read.

### D6 resolution taken

Resolved for now the way the owner directed: re-run TASK-0001/0002's gates at
the current HEAD rather than adding `SANCTIONED_EXCEPTIONS` entries. Flagged
because the arithmetic gets worse with every task, not better.

**Resolved by fix 01** (`docs/harness-fixes/01-attestation-freshness.md`): an
attestation allowlist (`.harness/attestation-paths.yaml`) plus a bounded
`review.py --range` that can end at a task's `commits[-1]` instead of current
HEAD, provided every commit since then is attestation-only. Gate staleness no
longer has a half-life of one commit for the paths on that allowlist.

---

## What TASK-0005 did in response

Nothing was laundered. Claims that cannot be proven with what exists are left
`blocking` with `proof: null` and an inline reason, TASK-0005 lands as `gated`
rather than `verified`, and D1/D2 are the reason it cannot honestly be
`verified` — not a judgment about the code, which is verified by every other
means available: 371 backend tests, mypy clean, frontend lint/typecheck/29
tests, and a 14-test browser suite passing against a 62-row accumulated table
with zero rows leaked.
