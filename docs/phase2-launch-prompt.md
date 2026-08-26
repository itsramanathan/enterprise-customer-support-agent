# Phase 2 launch prompt

Paste the block below verbatim as the first message of a new session in
`enterprise-customer-support-agent`. Nothing else is needed — every pointer
it needs is in the repo.

---

```
Start Phase 2 of this repo. Branch `dev`, HEAD 8e864c5, tree clean.

FIRST, before anything else:

    export PYTHONPATH=/Users/Ramanathan_1/Projects/OrgOS/platform/core
    python3 -m orgos.cli.main session-start

(The `orgos` console script is dead after the anaconda 3.14 upgrade — run
from source as above. `session-start` is not optional: without an open
session, `session-end` has nothing to close.)

Then orient by reading, in this order:
  - IMPLEMENTATION_LOOP.md          — the operative development loop
  - docs/phase2-plan.md             — the frozen Phase 2 plan, incl. the
                                      2026-08-26 addendum
  - .harness/tasks/TASK-0004.yaml   — Phase 2 slice 1, status `proposed`
  - .harness/tasks/TASK-0004.risk.yaml
  - docs/specs/phase1-contracts.md  — the Phase 1 contract you must not break
  - .harness/learned/repo-model/index.yaml — component -> files map

Run `python3 -m tools.harness.check` before you believe any completion
claim written in `.harness/`. It is the mechanical check; the prose is not.

--- STEP 0 (do this first, it is a real deliverable, not warm-up) ---

The e2e suite creates agents and never tears them down. The workspace has
accumulated ~2002 agents and the list page has no pagination, so the
dashboard is unusable. Three things, in order:

  1. Prune the agents table down to 5 agents — keep the 5 most recently
     created real ones, delete the rest. This is destructive against the
     dev database: show me the count before and after, and confirm with me
     before you delete anything.
  2. Fix the cause, not the symptom: every Playwright spec that calls
     `createAgent` must clean up what it created. Fixture-scoped teardown,
     not a per-spec afterEach bolted onto each file.
  3. Add pagination to the agents list so that even if fixtures leak again,
     the page stays usable. Backend + frontend.

Each of the three gets its own RED test commit then GREEN fix commit.

--- THEN TASK-0004 ---

Follow `docs/phase2-plan.md` §7 (execution order). Before implementation
starts, freeze the slice's contracts into `docs/specs/phase2-contracts.md`,
mirroring `docs/specs/phase1-contracts.md` — the plan's §108 says what goes
in it.

--- NON-NEGOTIABLE DISCIPLINE ---

- RED before GREEN, separate commits. No combined "add test + fix" commit.
- Root cause or nothing. Never patch instances.
- Zero tolerance for test failures — caused, uncovered, or pre-existing.
  No `@skip`, `xfail`, `xit`, `.skip` to make a suite pass. Ever.
- No hardcoded model IDs. Everything resolves through `api/config.py`.
- Browser QA is HEADED, not headless. Show me screenshots with the
  reasoning behind each check.
- Universal invariants come from the code, not from a hand-maintained
  list. If Phase 2 adds a table, `tests/invariants/` must enumerate it
  automatically. A guard that no-ops on empty input is a vacuous pass —
  assert discovery is non-empty before concluding zero violations.
- Evidence is commit-bound and needs quiescence: code changes first,
  evidence last. Only `TASK-NNNN.yaml` commits between gate steps.
- Orchestrate with subagents, then verify their claims by re-running the
  commands yourself. Do not accept a subagent's report as evidence.
- Use advisor at decision points — after orientation, before committing to
  an approach, before declaring done. Not as a rubber stamp.
- Do NOT push. Batch commits locally and ask me first.

--- AT THE END ---

    python3 -m orgos.cli.main session-end "<summary>"

Phrase that summary as imperative lessons — "never X", "always X when Y",
"avoid X", "prefer X over Y". The extractor is regex heuristics, not an
LLM; declarative prose ("Fixed X. Verified Y. Gates pass.") extracts zero
skills by design. For anything that must persist regardless, call
`python3 -m orgos.cli.main memory-store <key> <content>` explicitly.
```
