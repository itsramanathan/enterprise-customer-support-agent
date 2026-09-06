# Checkpoints

Append-only log. One entry per checkpoint. Written by an independent agent (separate
memory from the session being checkpointed) to avoid self-assessment bias. Do not edit
past entries except to append a `Superseded by` note if a later checkpoint corrects one.

## Relationship to `checkpoint.md` (repo root)

Root `checkpoint.md` is a **different artifact**: a "Design Checkpoint Log" from the
Phase-1 (TypeScript-era) design pass, dated 2026-08-15, with its own schema (scope,
open questions, confirmed decisions). It is not superseded by this file and this file
does not supersede it — they are separate series covering separate phases. Future
entries here should not silently treat root `checkpoint.md` as a prior entry in *this*
series.

---

## Schema (apply to every entry below)

1. **Header** — checkpoint id, date, session scope in one line, git anchor (last commit
   before this session's work → last commit at write time, or "no new commits" if the
   session's output is uncommitted).
2. **What was built** — split into two subsections, always:
   - **Committed** (cite commit hashes)
   - **On disk, uncommitted** (cite paths via `git status`)
   A checkpoint that reports work without this split repeats the exact failure mode
   this project's docs were caught in: claiming state that isn't verified against what
   actually persists.
3. **Contradiction check** — explicit, always, even when the answer is "none." State
   which prior checkpoint(s) were checked and the verdict.
4. **Token cost** — a field with an explicit provenance tag: `measured | estimated |
   not-instrumented`. Never fabricate a number to fill the field; `not-instrumented`
   plus the reason is a valid, complete entry. Future sessions capture `/cost` or
   `ctx_stats` output at task boundaries; the agent writing the checkpoint copies that
   number verbatim rather than estimating it.
5. **Learned behavior** — one entry per item, fixed three-line shape:
   - **Incident**: one specific, concrete line (what happened, where).
   - **Lesson**: one generalizable rule stated independent of this project's specifics.
   - **Applies when**: the trigger condition that scopes the lesson — this is the
     bias/variance control. Without it, lessons either overfit to the one incident or
     drift into vague truisms that fire on everything and mean nothing.
   Each item is also tagged with a **parameter type** (see below).

### Parameter types (open registry — expect more to be added)

| Type | Meaning |
|---|---|
| `assistant-mistake` | The assistant erred on its own. |
| `assistant-correction-of-user` | The assistant corrected the user (assistant was right). |
| `user-preference` | The user expressed a preference/constraint, not a correction of an error. |

Every learned-behavior item also carries a **Corrector** field: `user \| subagent \|
self` — who actually caught the mistake. This is orthogonal to parameter type: an
`assistant-mistake` can be caught by any of the three. Keeping corrector separate from
type avoids inventing a new type every time the catcher changes (e.g., a mistake caught
by a subagent instead of the user is still `assistant-mistake`, corrector `subagent`).
If a checkpoint has nothing for a given type, say so explicitly (`none this session`)
rather than omitting the row — an omission is ambiguous between "none happened" and
"not checked."

---

## Checkpoint 001 — 2026-08-22

**Scope**: Repository audit, doc-drift correction, CLAUDE.md authoring, TypeScript→Python
pivot, blueprint design pass. No feature implementation (explicitly out of scope per user
instruction).
**Git anchor**: `ea8d9ff`..`3ce6525` (5 commits total in repo history; only the last,
`3ce6525`, was made this session). Working tree was **not** clean at write time.

### What was built

**Committed** (`3ce6525` — "chore(build): add root toolchain and fix NodeNext ESM imports"):
- Root `package.json`/`package-lock.json` adding `typescript`+`vitest` so `tsc --noEmit`
  became actually runnable.
- 14 real NodeNext ESM errors (missing `.js` extensions on relative imports) fixed across
  `src/contracts/*.ts` and `src/pipeline/AgentOrchestratorSkeleton.ts`.
- `tsconfig.json` include widened to cover `tests/`.

**On disk, uncommitted** (per `git status --short` at write time — 24 changed paths):
- Full TypeScript→Python pivot: `src/` (all contracts, pipeline), `package.json`,
  `package-lock.json`, `tsconfig.json` deleted from the working tree; ADR 0004 modified
  (TypeScript blocks → Python `Protocol` classes).
- `HANDOFF_PROMPTS.md`, `IMPLEMENTATION_LOOP.md`, `LeftOver.md`, `NEXT_SESSION_HANDOFF.md`
  moved (git-detected renames) to `tmp/typescript-era/`.
- New, untracked: `BLUEPRINT.md` (Python ports-and-adapters architecture — hexagonal,
  `typing.Protocol` ports, one pattern per component, package tree, three-stage scaling
  narrative, 6 review revisions applied), `CLAUDE.md` (project-level, replacing an
  inherited byte-for-byte duplicate of the parent config), `docs/COMPONENT_INVENTORY.md`
  (12 components), `docs/COMPONENT_CONNECTIONS.md` (44 edges, 8-step trajectory, mermaid).
- `whiteboard/package-lock.json` modified (uncommitted change to a tracked file, not
  investigated further — out of this checkpoint's scope).
- **None of the above uncommitted work has been pushed or committed.** If the session
  environment is lost before a commit, this entire pivot and all four new documents are
  gone. This is a standing risk, not a hypothetical — flagged, not fixed (fixing it is
  outside this checkpoint's write scope).

**Also discovered, not part of "built" but load-bearing**: `CLAUDE.md` (uncommitted,
written this session at 06:20) still documents the deleted TypeScript world verbatim —
`npm run typecheck`, `tsc --noEmit`, `IMemoryStateStore.ts`, `npm test` — i.e. the
doc-drift problem this session was partly created to fix now has a **new instance**,
introduced by this session's own artifact, not yet corrected. Recorded as an open item.

### Contradiction check

Checked against: root `checkpoint.md` (Phase-1 design log, see relationship note above —
different series, no contradiction possible by construction) and this file (no prior
entries — this is Checkpoint 001).
**Verdict: no prior checkpoint in this series exists to contradict.** First entry.

### Token cost

`not-instrumented`. No per-task token counts were captured during the session; none are
invented here. Gap for future sessions: capture `ctx_stats` or `/cost` output at each
task boundary and paste the number into this field verbatim — this field only becomes
real once that capture habit exists upstream of the checkpoint write.

### Learned behavior

**Item 1 — Type: `assistant-mistake` — Corrector: `user`**
- **Incident**: Began implementing a Memory module (backend Protocol, mock Redis
  backend, env config, stubbed store) that the user had not asked for; had to delete
  the scaffolding after the user objected.
- **Lesson**: An explicit "focus on X, not implementation" instruction scopes *all*
  code-shaped output, including scaffolding and stubs framed as preparatory — "just a
  skeleton" is still implementation from the user's perspective.
- **Applies when**: The user has bounded a session to design/audit/understanding and no
  explicit "start implementing" instruction has been given since.

**Item 2 — Type: `assistant-mistake` — Corrector: `subagent`**
- **Incident**: Claimed ADRs 0032–0036 "record no decision" based on scanning markdown
  headings only. A subagent opened the files and found the decisions present, nested
  inside "Context & Problem Statement" rather than under their own heading — a false
  negative from structural (heading-based) detection standing in for content review.
- **Lesson**: Structural pattern-matching (heading presence, filename convention, section
  count) is a proxy for content, not a substitute for it — treat a structural scan as a
  hypothesis to verify by reading, never as a finding to assert.
- **Applies when**: A completeness/correctness claim is about to be made from scanning
  document structure (headings, file lists, directory presence) rather than full content.

**Item 3 — Type: `user-preference`**
- **Incident**: User set, session-scoped: no implementation this session; do not consult
  a named advisor tool this session; subagents (Sonnet) do the generative work, this
  agent orchestrates and reviews only; blueprint output must contain no logic; keep
  responses non-verbose; checkpoints must be written by a separate agent with
  independent memory to avoid self-assessment bias.
- **Lesson**: Session-scoped role and tool constraints (who generates vs. who reviews,
  which tools are off-limits, what output category is banned) are as binding as content
  instructions and don't expire until the user lifts them — re-check them before each
  new sub-task, not just at session start.
- **Applies when**: A new sub-task begins mid-session and the original constraint set
  hasn't been explicitly revisited or lifted.

**Item 3b — Type: `user-preference` (durable, not session-scoped)**
- **Incident**: User supplied a standing set of anti-slop engineering rules: single
  intent per change, no dead code or TODOs, no abstraction without demonstrated need,
  prefer descriptive naming over comments, self-review every change for
  simpler/smaller/splittable.
- **Lesson**: Distinguish preferences bounded to "this session" from preferences stated
  as general engineering discipline — the latter carry forward to all future sessions
  on this project by default and should not need re-issuing.
- **Applies when**: Any future implementation work begins on this project — this rule
  set applies before the first line of code is written, not just when restated.

**Item 4 — Type: `assistant-correction-of-user`**
- `none this session`. The 6 blueprint revisions were corrections of a subagent's draft,
  not of the user — no instance of the assistant correcting the user was found in the
  record. Recorded explicitly rather than omitted, per schema.

---

## Checkpoint 002 — 2026-08-22

**Scope**: The Phase 0 build (three parallel agents: FastAPI app, Next.js dashboard shell,
compose stack with one-shot migrate service), its defects and fixes, and the learned-harness
build that followed. Written after implementation was explicitly approved by the user,
superseding Checkpoint 001's session-scoped "no implementation" constraint (see
Contradiction check).
**Git anchor**: `37f2bc6`..`a1464ee` (verified via `git log --oneline 37f2bc6..dev`; `dev` HEAD
is `a1464ee`). Working tree is clean (`git status --short` empty) — everything below is
committed.

### What was built

**Committed**:
- `987c7b7` feat(api): add Phase 0 application API.
- `a3459b1` feat(frontend): add Phase 0 dashboard shell.
- `1d71ea5` feat(infra): add compose stack and CI workflows.
- `562c923` fix(skeleton): correct two Protocol type errors.
- `7f2b49b` fix(auth): sign session cookies and close the redirect loop — verified by reading
  the commit body and diff: replaces unsigned base64-JSON cookies with HMAC-SHA256 + constant-
  time comparison, refuses to issue/accept sessions without `SESSION_SECRET`, restricts the
  post-login redirect to same-origin relative paths (closing the open `?from=` redirect), adds
  `secure` outside local dev, and moves the signed-in check from Edge to Node runtime (the Edge
  runtime cannot verify signatures, so it had been treating cookie presence as proof of a valid
  session — any invalid cookie produced an infinite login/dashboard redirect loop). This fourth
  defect (the redirect loop) is documented in the same commit as found and fixed alongside the
  three requested findings, consistent with "found unprompted."
- `70d9acd` fix(frontend): make the agent card fill its grid cell — verified: a 10-line CSS
  diff in `frontend/src/app/globals.css`; commit message confirms the `Link`-renders-inline-
  anchor root cause and a missing `list-style` reset, plus an added focus ring.
- `e7b1ae2` ci(frontend): run the test suite.
- `5332f0e` feat(harness): seed learned memory and the task ledger.
- `b535177` feat(harness): add kickoff, retrieval, gate, and experience compiler.
- `e9fc9e9` feat(e2e): add browser QA gate.
- `d75e53a` chore(gitignore): ignore Playwright caches and reports.
- `8215d81` test(harness): enforce migration immutability.
- `85124c7` fix(ci): install pyproject `[dev]` extra in python-ci instead of a duplicated tool
  list — verified: `pyproject.toml` `[project.optional-dependencies].dev` includes `httpx`, and
  `python-ci.yml`'s own header comment states this replaced a hardcoded list that had dropped
  `httpx` and broken `starlette.TestClient`.
- `a1464ee` fix(ci): bump frontend-ci Node to 20.19.5 to match rolldown's engines range —
  verified: `frontend-ci.yml` pins `node-version: "20.19.5"` with an inline comment explaining
  rolldown's `^20.19.0 || >=22.12.0` engines range and why 20.18.1 silently produced no native
  binding.
- `285dffc` chore(gitignore): ignore Python build, cache, and trace-log artifacts — this commit
  as committed is clean (only `.gitignore`, 12 lines added); it does not itself show the
  reported "swept staged TypeScript deletions into an unrelated commit" defect, which is
  consistent with that defect having been caught and reset *before* this commit was made (see
  ORCHESTRATOR ERROR below — unverifiable from final history by construction, since a caught
  mistake leaves no trace once split out).

**On disk, uncommitted**: none — `git status --short` returned empty.

**Independently re-verified in this checkpoint** (not merely re-stated from the session record):
- `.venv/bin/python -m pytest -q` → 53 passed, 1 warning (pytest/starlette deprecation notice
  only), 0.59s.
- `.venv/bin/python -m mypy src tools/harness` → Success: no issues found in 81 source files.
- `docker ps` showed the compose stack (postgres, redis, app, frontend) already up and healthy;
  `cd e2e && npx playwright test` against that live stack → 5 passed (1.9s): forged-cookie,
  agents-list, login-wall, playground-empty-state, build-coming-next.
- `gh run list --branch dev --limit 4` → latest `python-ci` and `frontend-ci` (sha `a1464ee`)
  both `completed / success`; the push immediately before (`d75e53a`) shows both `completed /
  failure` — CI was red before the two CI-fix commits and green by the anchor's end.
- `gh run list --workflow=harness-gate.yml --branch dev --limit 5` → no runs at all; confirmed
  via `gh api .../branches/main/protection` that required contexts are only
  `test-and-typecheck` and `lint-typecheck-build` — `harness-gate` is not a required check.
- `DEC-05` confirmed present in `.harness/kickoff.yaml:65`.

### Contradiction check

Checked against Checkpoint 001. Checkpoint 001 recorded a session-scoped constraint: no
implementation, subagents generate only, this agent orchestrates/reviews only. This checkpoint
covers a session in which implementation *did* happen (Phase 0 build, fixes, harness build).
**Verdict: resolved contradiction, not a violation** — the user explicitly approved
implementation after Checkpoint 001 was written; Checkpoint 001 itself flagged its constraint
as the state as of that session, not a permanent rule. No other prior checkpoint exists to
check against.

### Token cost

`not-instrumented`. Checkpoint 001 asked future sessions to capture `/cost` or `ctx_stats`
output at task boundaries and paste it here verbatim. That capture habit was not present in
this session's record — no such output appears anywhere in the raw record handed to this
checkpoint. Gap persists; not invented here.

### Learned behavior

**Item 1 — Type: `assistant-mistake` — Corrector: `subagent`**
- **Incident**: The orchestrator told one agent migrations run at application startup, then
  separately told another agent to add a one-shot `migrate` compose service — two conflicting
  implementations of the same concern. The first agent flagged the conflict instead of
  silently picking one; the orchestrator reversed its own directive, deleting working, tested
  code rather than the subagent's.
  Lesson: when two directives from the same orchestrator conflict, the correct subagent
  response is to surface the conflict, not silently resolve it in either direction — silent
  resolution hides the orchestrator error instead of forcing it to be fixed at the source.
  Applies when: a subagent notices its assigned work would duplicate or contradict another
  in-flight or already-completed task from the same orchestrator.

**Item 2 — Type: `assistant-mistake` — Corrector: `self`**
- **Incident**: A `git add .gitignore && git commit` swept already-staged TypeScript deletions
  into an unrelated commit. Caught on inspection, reset, and split into separate commits (final
  history shows `285dffc` as gitignore-only, consistent with the split having happened).
  Lesson: a scoped-looking git add command is not scoped by its argument list alone when other
  files are already staged — check `git status`/`git diff --cached` immediately before any
  commit, not just before staging.
  Applies when: committing after any prior staging activity in the same session, especially
  when the commit message implies a narrow, single-purpose change.

**Item 3 — Type: `assistant-mistake` — Corrector: `user`**
- **Incident**: The orchestrator added a CI step to run the frontend test suite and described
  it as closing a coverage gap, when that step had never once passed; it then nearly configured
  branch protection requiring two checks that were failing at the time.
  Lesson: describing a newly added but never-green CI step as "closing a gap" misrepresents
  status as capability — a check must be observed passing before it is described as closing
  anything, and before it is proposed as a required branch-protection check.
  Applies when: adding or wiring a CI check that has not yet produced a passing run, especially
  right before proposing it as a required/blocking gate.

**Item 4 — Type: `assistant-mistake` — Corrector: `subagent`**
- **Incident**: Three agents edited `docker-compose.yml` concurrently; one edit failed
  mid-write, and dead `NEXT_PUBLIC_*` config survived because two agents each held a
  correct-but-stale view of the file.
  Lesson: concurrent edits to one shared file by independent agents can each be locally correct
  against the view they last read and still leave the merged file inconsistent — either
  serialize edits to a single shared file or have one agent own it and re-read immediately
  before each write.
  Applies when: more than one agent is directed to modify the same file in the same work
  session without an explicit ownership or serialization rule.

**Item 5 — Type: `assistant-mistake` — Corrector: `self`**
- **Incident**: A migration was edited in place after it had already been applied to a live
  volume.
  Lesson: once a migration has run against any environment's data, it is immutable — a needed
  change is a new migration, never an edit to the applied one, because downgrade/upgrade
  history and already-migrated volumes silently desync otherwise. (This is now enforced by
  `8215d81` test(harness): enforce migration immutability, confirmed present in git history.)
  Applies when: a migration file that has already been run against any database (local,
  CI, or shared) needs a correction.

**Item 6 — Type: `assistant-mistake` — Corrector: `subagent`**
- **Incident**: Two CI failures were invisible locally: `python-ci` installed an ad-hoc tool
  list instead of the package's own `[dev]` extra, so `httpx` was missing and
  `starlette.TestClient` broke; `frontend-ci` pinned Node 20.18.1, below the rolldown binding's
  engines range, so npm silently skipped the optional native dependency. Both fixed and
  verified present in `python-ci.yml`/`frontend-ci.yml`/`pyproject.toml` above.
  Lesson: a CI dependency list maintained separately from the project's own dependency
  manifest will drift from it silently — CI should install the same declared extra/lockfile
  the project uses locally, not a hand-maintained parallel list, or the two will pass and fail
  independently of each other.
  Applies when: writing or reviewing a CI step that installs dependencies for a project that
  already declares its own dependency manifest/extras.

**Item 7 — Type: `assistant-correction-of-user`**
- **Incident**: An agent refused to invent an eleventh open decision the orchestrator had
  wrongly claimed existed; an agent disproved the orchestrator's hypothesis that the lockfile
  was missing a Linux binding and found the real engines-range cause instead; an agent argued
  DEC-05 (confirmed present at `.harness/kickoff.yaml:65`) should influence rather than block
  Phase 5, and was accepted; an agent corrected the orchestrator's claim that a file had not
  been written when it had. All four accepted by the orchestrator.
  Lesson: a subagent's disagreement with the orchestrator's stated premise is worth checking
  before proceeding on that premise — in this session every one of these corrections was
  right, so the orchestrator's initial claim was the less reliable input in each case, not the
  subagent's pushback.
  Applies when: a subagent pushes back on a factual premise, count, or causal claim the
  orchestrator asserted, rather than complying with the resulting instruction.

## Checkpoint 003 — 2026-08-29

State at the end of the control-plane + TASK-0013/0014 session (branch `phase-2`, local only, not pushed).

- Control plane: `tools/controlplane/` (FastAPI + stdlib HTML, `python3 -m tools.controlplane --root .`), read-only observer over `.harness/` + git; derived state machine, claim/observed/verified split, worktree awareness, subtask sidecars (`TASK-NNNN.subtasks.yaml` + `.harness/briefs/`), plain-language column, stall detector. Design: `docs/controlplane/design.md`; map: `docs/controlplane/architecture-map.md`.
- TASK-0013 (file journey UI) and TASK-0014 (URL security kernel, contracts §14, ADR 0040) `complete` on their task branches, merged at f27f7dc and 44be292. Each ran as six subtasks in its own worktree, every subtask independently reviewed (Opus) before acceptance; reviews found and fixed real defects (RSC render-prop 500, octal-literal DNS bypass, chunked-body cap, relay traversal, sitemap fan-out).
- Learned: EXP-0015..0021, INV-NET-0001 (single egress), LIM-url-kernel-reviewer-advisories; attestation allowlist widened to docs/learning, docs/controlplane (owner decision).
- Owed next: batch re-gate of TASK-0001..0014 at HEAD (all stale from non-attestation commits), then TASK-0015 (incl. DEC-04 `openai_compatible` subtask), TASK-0016.
- Process lessons: silent subagents are not progress (poll worktrees after ~30 min; endgame-0014 stalled ~4 h with an uncommitted gate record); worktrees need `PYTHONPATH=src`, `.env`, npm install, shifted compose ports + distinct project name, `--profile clamd down`; gates run from a clean shell (gate.py spreads os.environ).
  Applies when: resuming Phase 2 work, or orchestrating subtasks across worktrees.

## Checkpoint 004 — 2026-08-30

State at the end of the TASK-0015 session (branch `phase-2`, local only, not pushed). 15 of
16 Phase 2 tasks now `complete`; gates for all tasks are stale by design, pending ONE final
batch re-gate after TASK-0016 merges.

- TASK-0015 (URL snapshot model and synchronisation, contracts §15 + §14.12, ADR 0042,
  migration `0011_knowledge_pages`) `complete`, merged to `phase-2` at `b7044de`. Gates pass
  at `9c4373f`, agentic pass `697a13a`. Ran as eight subtasks (`.1`–`.8`) in worktree
  `../wt/TASK-0015` (branch `task/0015-url-sync`, ports frontend 3400 / api 8400 / postgres
  55832 / redis 6779 / e2e 3710), each independently reviewed before acceptance; review
  found and forced a fix for the mutation-surface check being silently inert with an empty
  `commits` list, and the recorded flake root cause (`LIM-live-stack-test-races`) was
  overturned by measurement mid-task and its scoped architectural fix dropped by orchestrator
  ruling.
- Learned: `EXP-0022..0026` (secret's two escape routes, dev-only dependency invisible to
  every dev check, bulk `git add` misattributing another subtask's files in a shared
  worktree, a recorded flake cause overturned by measurement, filling `commits` arming a
  mutation-surface check an earlier verify pass didn't see).
- TASK-0016 prepared, not started: worktree `../wt/TASK-0016` (branch `task/0016-url-ui`,
  ports frontend 3500 / api 8500 / postgres 55932, clamd port 3410, redis 6879) exists with
  `.env`/npm installed; briefs `.harness/briefs/TASK-0016.*` and sidecar
  `.harness/tasks/TASK-0016.subtasks.yaml` installed; kickoff/factory point at 0016. Trimmed
  2026-08-30 (owner decision): `.6` (poisoned-content text-node proof) merged into `.7`
  verbatim, and `.7`'s accessibility scope narrowed to the existing accessible-name/keyboard/
  announced-state precedent (`knowledge-file-journey-a11y.spec.ts`) — no new a11y library.
  Planned wave order: `.1` alone first, then `(.2, .3)`, then `(.4, .5)`, then `.7`, then `.8`
  endgame.
- Open items: 80 stale-gate findings recorded at `921e69c` still unresolved, folded into the
  final batch re-gate; the retrieval-preview panel never renders `page:` provenance — first
  job of TASK-0016.4; a port-parity flake and the parked accepted-risk rows' doubles on a
  mutation surface remain open against the final re-gate; push to GitHub remains an owner
  decision, unmade.
- Next-session trigger, verbatim from `docs/phase2-close-plan.md` §0:
  > Resume Phase 2: execute docs/phase2-close-plan.md step 3 (trimmed 2026-08-30: .6 merged
  > into .7 verbatim; a11y = existing file-journey precedent). Start TASK-0016 in
  > ../wt/TASK-0016 — briefs installed; dispatch .1 (opus).
  Applies when: resuming Phase 2 work after TASK-0015, or orchestrating TASK-0016's subtasks.

## Checkpoint 005 — 2026-08-31 — TASK-0016 complete, phase-wide re-gate green

- Batch re-gate of all 15 live tasks complete at `04eab00`: `python3 -m
  tools.harness.check` exits 0 — **0 blocking findings, 11 warnings** (the
  warnings are the accepted LIM/limitation records). All gates
  (developer_loop, agentic_loop, browser_qa) pass per task at their
  re-stamped heads; evidence in `.harness/evidence/regate-2026-08-31/`.
- Flake tax, recorded honestly: full-suite browser rolls failed ~1 random
  spec per roll (durable-jobs api-restart, url-journey 1280 — both the
  recorded LIM-live-stack-test-races shapes). TASK-0015's gate needed 3
  rolls, TASK-0016's 4. Three background driver runs were reaped by the
  environment; the batch finished as chunked foreground runs.
- **Correction:** commit `04eab00`'s message credits a pre-run prune of
  leaked infra-test knowledge_sources. That prune transaction ROLLED BACK
  (knowledge_blobs FK violation, `DELETE 0`) — the attempt-4 pass was
  ordinary roll variance. The leaked `e2e file upload` / `e2e storage
  summary` sources (~720) are still in the compose DB; pruning them needs
  a blobs-first delete order and is left for step 4 / a hygiene task.
- Step 4 (owner): release notes rev 9, progress overview, kickoff.yaml
  `last_verified_commit` update + EXP records (that doc batch re-stales
  gates by design — `04eab00` stays the point-in-time proof), then push +
  PR `phase-2 → dev`.

## Checkpoint 006 — 2026-09-05 — harness batch (Sessions A+B) landed, phase-wide re-gate green

- Batch re-gate of all 15 live tasks complete at `79176ac`: `python3 -m
  tools.harness.check` exits 0 — **0 blocking findings, 34 warnings**
  (9 accepted LIM records, 15 `analysis.predates` grandfather dispositions,
  8 `commits.chain_unverified` reports, 2 pre-existing `commits.*`).
  Evidence in `.harness/evidence/regate-2026-09-05/` (gitignored).
- What the batch landed (phase-2 `64ef3d8` → `37588e4`, then ledger-only
  commits): fix 16 U2–U10 (analysis completeness/placeholder, first-impl-
  commit attestation entailment with `analysis_disposition: predates` on
  all 15 live tasks, sites-touched, tier understated, predicted_files drift,
  defect reproduction + EXP auto-draft, `review.py --attest-analysis`,
  `_cosmetic.py` behaviour-preserving classifier with a differential
  slash guard, `gate.py` localized developer_loop); `check.py
  --delegate-proof-kinds infra,browser` for CI; M1 frozen-proof-id
  cross-check, M2 fake↔Protocol invariant (INV-API-0002), M3 `commits:`
  chain report; R3 `allowed_ports` bound (§16.10); e2e run cleanup
  (`maintenance.prune_e2e`, Playwright globalTeardown); P-HK test renames;
  CI hardening from three probe runs: python-ci runs against the compose
  stack with full history, `defaults.run.shell: bash` (the old
  `pytest | tee` step was fail-open), screenshot dirs resolve via one helper
  (macOS-only literals removed), parser-sandbox platform pin, Python ≤3.12
  IDNA case bug in `url/canonical.py`, relative perf assertion, storage-bar
  sub-pixel fill (`storage-bar__fill--nonzero`), retrieval-preview hydration
  race. Every unit: RED→GREEN separate commits, independent Fable review.
- CI evidence at `37588e4` (probe #3, throwaway branch, deleted):
  harness-gate/browser-qa 69/69 green (first ever), frontend-ci green,
  python-ci 2760 passed with the harness-check job red only on the
  then-stale gates — this re-gate clears that.
- Flake tax this roll: TASK-0004 attempt 1 (browser_qa), TASK-0015 attempt 1
  (CAS-activation infra test + url-journey 390) — both recorded
  LIM-live-stack-test-races shapes; every task passed on the next attempt.
  Background driver chunks are killed for low memory on this host; the
  batch ran one task per foreground call.
- `kickoff.yaml` was written BEFORE this re-gate (commit `c12bbed`) and
  must not be touched now: the re-gated proof sha is `79176ac` and lives
  here, not there (cc6b44b's mistake, not repeated).
- Next: push `phase-2`, PR #1 checks; owner merges with
  `git checkout dev && git merge --ff-only phase-2 && git push origin dev`
  (a GitHub squash/merge/rebase mints a new sha and stales every gate).
  Then Phase 3 entry (TASK-0017+, HARNESSED_LOOP design) — see
  docs/phase2-close-plan.md §5 session C.
