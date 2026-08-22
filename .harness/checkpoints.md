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
