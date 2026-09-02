# Enterprise Customer Support Agent — progress overview

*Written 2026-08-29, last updated 2026-08-30, in plain language, for anyone who needs to explain or follow the project. The
technical record is `docs/releases/phase2-slice1-release-notes.md`; the mechanical truth is
`python3 -m tools.harness.check` on the `phase-2` branch.*

## What we are building

A support agent that a company can train on its own knowledge — pasted text, Q&A pairs, uploaded
files and (later) web pages — and then put in front of customers. Teams manage it from a web
dashboard; the agent answers from the company's own material, shows where each answer came from,
and hands off to a human when it should. It is built so that several companies ("workspaces") can
share one installation without ever seeing each other's data.

The work is planned as eight phases (0–7). We are in **Phase 2**.

## Where we are, in one paragraph

The dashboard exists, users can sign in, and a team can create an agent, set its behaviour, and
publish a version safely. An agent can now be taught: people add text and Q&A sources, press
**Train**, and a background worker turns that material into searchable knowledge without the web
server having to stay alive for it. As of this week the agent can also **store uploaded files**
safely, with per-workspace storage limits and automatic clean-up of half-finished uploads, and
**learn from those files**: they are virus-scanned and their text is extracted inside an isolated,
resource-limited process before the agent is trained on it. As of this evening there is also a
**screen for all of it** — drag-and-drop upload, file rows with scan status, a preview that says
plainly which version the agent is actually using, downloads and storage bars — and the **safe
way to fetch a web address** is built and proven, though nothing calls it yet. What the agent
still cannot do is learn from websites end to end, or answer customer questions in a chat — those
are the last two steps of Phase 2 and the later phases.

## Done so far

### Phase 0 — a product you can open (done)
- One command starts the whole stack locally (database, cache, API, web app).
- A polished dashboard shell shows the full intended journey — Workspace, Agents, Playground,
  Build, Sources, Channels, Activity, Analytics, Helpdesk, Settings — and marks what is available
  versus coming next.

### Phase 1 — workspaces, users, agents, safe configuration (done)
- Sign-in with secure sessions; every screen and API call is checked against the user's role
  (viewer, editor, admin, owner) and workspace. Someone from another workspace gets the same
  "not found" as a nonexistent record, so nothing leaks.
- Create agents; set instructions, guardrails, model choice and temperature as a **draft**, then
  **publish** a version. Published versions are frozen — they can never be edited in place.
- Every change that matters writes an audit record in the same database transaction.

### Phase 2 so far — teaching the agent (in progress: 5 of 7 remaining steps done)

**Knowledge sources and training (shipped).** Builders add text or Q&A sources to an agent. Each
edit creates a new, immutable version. Personal data is scrubbed *before* anything is stored.
Pressing Train splits the material into chunks, computes embeddings, and switches the agent to the
new version in one atomic step — a failed training leaves the previous version serving. A retrieval
preview shows which sources an answer would draw on. All of this is proven in a real browser.

**Secure file processing (shipped, TASK-0012).**
- The agent can now **learn from uploaded files**: pressing Train on a file source makes the
  background worker scan the file, extract its text, scrub personal data, and then chunk, embed
  and activate exactly as for text sources. The web server never opens the file.
- Extraction runs in a **separate, disposable child process** with hard ceilings on CPU time,
  memory, pages, decompressed size and output size, and a wall-clock kill switch. A hostile file
  can at worst exhaust that child; the worker survives and moves on. Nothing that happens inside
  the child comes back except plain text or a typed error.
- Before any extraction, the file's real signature is checked against its declared type
  (disguised or "polyglot" files are refused), encrypted PDFs/DOCX are refused, and archives are
  measured from their directory — a nested archive or a "zip bomb" is refused before a single
  byte is unpacked. XML/HTML is parsed with entity expansion off. A file that yields no text is
  refused rather than activated empty.
- **Malware scanning** runs before extraction through a pluggable scanner: `none` for local
  development (recorded as "skipped", refused in production unless an operator opts in
  explicitly) and **ClamAV** (`clamd`, a compose profile) for real deployments. A flagged file
  fails training, is never opened by the parser, and can no longer be downloaded. Admins can
  queue a **rescan** of a stored file after signature updates.
- Every failure reaches the user as a short, fixed message with a support code and a
  machine-readable kind (e.g. `content_encrypted`) — never an internal error, path or trace.
- Design record: the file's extracted text is written into its version row **exactly once** — a
  one-shot allowance in the database trigger that otherwise freezes versions forever.
- Found and recorded along the way: macOS cannot enforce a memory ceiling on child processes,
  so memory enforcement became an explicit setting (`rlimit` in deployment; `none` allowed only
  in development/test, and the worker refuses to start in production without it).

**Handoff defect batch (shipped).** Four problems found in review were fixed at their root: the
test stack could silently run against the wrong database (now every process checks the database's
identity and refuses on mismatch); database and cache ports were exposed on all network interfaces
(now loopback by default); internal error text reached users (now translated messages with a
support code); and the Data Sources page had unstyled states (now every state has a rule and an
invariant enforces it).

**Durable training jobs (shipped, TASK-0010).** Training used to run inside the web request. Now
the request only records a job; a separate **worker** process claims it from the database under a
lease, runs every step so that a crash and retry converge on the same result, and recovers work
abandoned by a dead worker. A scheduler process exists for nightly work. Proven by restarting the
API mid-training in a browser test and watching the job still finish.

**File storage foundation (shipped this week, TASK-0011).**
- Upload a file as a knowledge source (or a new version of one). The file is **streamed** to disk
  while being counted and hashed — never held whole in memory — and refused the moment it exceeds
  the declared size or the configured maximum.
- Each workspace has a **storage quota** checked under a database lock, so two simultaneous
  uploads cannot both squeeze past the limit.
- Every stored file has a **ledger row** with a lifecycle (reserved → written → finalized). A
  **reconciler** job, running on its own queue, cleans up uploads that died half-way and flags
  files whose bytes went missing, so nothing broken is ever served.
- Downloads return the exact bytes, as an attachment, with headers that stop browsers guessing
  the content type; file names are cleaned and scrubbed of personal data.
- Two storage views: one per agent (any member), one per workspace with a per-agent breakdown
  (admins).
- Along the way, two latent test-suite problems were fixed for good: tests that pinned a fake
  date expired against the real clock at midnight (now the app has one injectable clock), and
  tests that faked "old" rows were being cleaned up by the live reconciler (now tests pass a
  clock instead of faking timestamps).

**File journey in the UI (shipped this evening, TASK-0013).** The upload screen the last two
steps deferred. An editor drags a file in (or picks one, or uses only the keyboard) as a new
source or a new version of an existing one; each file shows as a row with its name, size, type
and scan badge. The version indicator distinguishes **"latest"** from **"what the agent is using
now"**, and either can be previewed without confusing the two — the single most common way to
misread a knowledge base. Files download through the app, an agent-level storage bar shows what is
stored, and admins get a workspace **Settings › Storage** card. Errors are the translated
messages, never raw text. Proven in a real browser at both desktop (1280) and phone (390) widths.

**Safe web fetching (shipped this evening, TASK-0014).** Before the agent can learn from websites,
it has to be able to fetch a web address that a *customer* typed without being tricked into
calling into our own network. That is now one component, and only one: it looks the address up,
refuses if any answer points anywhere private (loopback, internal ranges, cloud metadata, and the
decimal, octal and hexadecimal spellings people use to disguise them), and then connects to the
exact address it approved — while still verifying the site's certificate against the original
name. There is deliberately no separate "is this address safe?" function a caller could ask and
then ignore, which is what closes the classic rebinding hole. Proxy settings in the environment
cannot redirect it, redirects are re-checked in full at every hop and capped at five, robots.txt
is always obeyed, and sitemaps are depth- and size-limited. An automatic check over the whole
codebase now enforces that **no other module may open an outbound connection**. Nothing calls this
yet; TASK-0015 is what will.

**Numbers at the last checkpoint (2026-08-29 evening, TASK-0013 and TASK-0014 complete):** 1,854
automated backend tests (run with the worker, scheduler and reconciler live), 167 frontend unit
tests across 15 files, 58 browser end-to-end tests all run headed against the live stack, 13 of 13
tracked tasks gated (three gates each), 21 and 27 blocking safety claims individually proven for
the two new steps, 0 blocking findings in the project's own mechanical checker.

**A control room for the work itself.** New this session: `tools/controlplane`, a read-only
dashboard over the project's own ledger and git history (`python3 -m tools.controlplane --root .`).
It never writes anything. Its discipline is that every number it shows is labelled as one of three
things — what a record *claims*, what can be *observed* right now from git, or what the checker
actually *verified* and at which commit — and anything it cannot establish is shown as
"unavailable" with a reason rather than guessed. It also notices when a piece of work has gone
quiet with an unsaved result, which is how a four-hour silent stall was caught this session.

## Update — 2026-08-30: websites can now be kept in sync

**Learning from websites (shipped 2026-08-30, TASK-0015).** The safe way to fetch a web address
(built last session) is now actually used. A tenant names a website and the service keeps a dated,
unchangeable snapshot of it: each visit records which page copies belong to it, and only that
membership decides what an answer can quote. A page that has not changed since the last visit
costs nothing to re-check — its old copy is simply reused rather than re-read and re-indexed —
which is also what keeps an unchanged page answering exactly as it did before, instead of quietly
drifting after every nightly check. A page removed from the site stops being quoted the moment the
next visit lands, without deleting anything: the exact words behind an answer given last month are
still there to show. One page failing to load does not spoil the rest of the site, and a source
that keeps failing is backed off automatically — retried in an hour, then four hours, then once a
day, capped there. An admin can ask for every website of an agent to be re-checked from one
button; asking twice never queues the work twice. The retrieval preview now carries which page and
fetch date an answer came from behind the scenes, though the screen does not print it yet — that
is next. Along the way, the long-open question of which service turns text into searchable numbers
in production was finally settled and built, guarded so a misconfigured deployment refuses to
start rather than quietly returning meaningless answers; and two unrelated defects were found and
closed for good — a settings-crash screen was quietly printing a secret key, and a production
container that had passed every automated check turned out unable to start at all.

**Numbers at this checkpoint (2026-08-30, TASK-0015 complete):** 2,018 automated backend tests, 167
frontend unit tests across 15 files, 60 browser end-to-end tests all run headed against the live
stack, 15 of 16 tracked Phase 2 tasks gated and complete (three gates each), 0 blocking findings in
the project's own mechanical checker. **One task remains** — TASK-0016, the screen for managing all
of this — before Phase 2 closes; a single final re-gate of all 16 tasks is deferred to after it
merges rather than repeated after every intermediate step. Still true: **none of this has been
pushed**, and the project's continuous-integration system has never run on this branch.

## Update — 2026-08-31: the corpus has a screen, and Phase 2 is closed

TASK-0016 delivered the management surface for everything Phase 2 built: URL sources are
created and edited with validated crawl settings; hundreds of sources are searched,
filtered and acted on in bulk with a typed-count confirmation and a per-source outcome
each; a re-enabled source says plainly that it must be trained again — because re-enable
now genuinely clears the active version rather than silently resuming a snapshot nobody
re-approved, a contradiction found in the contract itself and resolved by measurement
against three candidate semantics. Sync state, per-page failures and page provenance are
rendered at last. All 8 contract-frozen browser proofs pass headed; the full browser
suite is 69/69.

After the merge, a single batch re-gate re-stamped **all 15 live tasks at the final
commit**: the project's mechanical checker reports **0 blocking findings at `04eab00`**.

**Numbers at this checkpoint (2026-08-31, Phase 2 complete):** 2,062 automated backend
tests, 253 frontend unit tests across 19 files, 69 browser end-to-end tests run headed
against the live stack, 16 of 16 tracked Phase 2 tasks closed (15 gated at final HEAD;
TASK-0003 abandoned by design), 0 blocking findings.

## Pending

### Rest of Phase 2 (one step)

| Step | What it delivers | Why it matters |
|---|---|---|
| **TASK-0016 Corpus management UI** *(done 2026-08-31 — Phase 2 complete)* | Add/edit URL sources, search and filter, bulk train, re-enable, see per-page failures; storing and validating the crawl settings whose shape TASK-0014 already fixed; render the page provenance TASK-0015 now returns. | Day-to-day management of a large knowledge base. |

Phase 2 is finished when this is complete, verified and gated. The remaining "analysis before
change" harness steps are still owed as a separate batch.

### Recently completed Phase 2 steps

| Step | Status |
|---|---|
| TASK-0013 File journey in the UI | done 2026-08-29 |
| TASK-0014 URL security kernel | done 2026-08-29 |
| TASK-0015 URL snapshots and sync | done 2026-08-30 |

### Later phases (not started)
- **Phase 3 — Playground and conversation runtime.** Actually answer questions in the browser
  with citations, streaming and memory. Its entry blocker — which embedding provider to use in
  production — is now settled in principle and built as part of TASK-0015.
- **Phase 4 — Website channel.** Embed the agent on a customer website.
- **Phase 5 — Activity and feedback loop.** See real conversations and correct weak answers.
- **Phase 6 — Actions and human handoff.** Resolve requests, with approvals and escalation.
- **Phase 7 — Enterprise operations.** Quality gates, more channels, production hardening
  (Kubernetes, S3-style storage, backups).

## How we keep quality honest (why you can trust the numbers)

- Every change ships as a failing test first, then the fix, in separate commits.
- A project-specific checker (`tools/harness`) validates that each task's tests actually exist,
  run and pass at the current commit, that a reviewer other than the implementer signed off, and
  that browser tests ran against the live stack. "Done" is derived by that checker, never typed in.
- Rules the code must never break (for example: raw file bytes never enter the database; only a
  worker holding a lease may write a job's result) are written as automatic checks over the whole
  codebase, not just spot tests.
- Known gaps are registered openly with a review date rather than hidden. Three such gaps were
  added this session, all from the safe-fetching review: small conservative imprecisions that
  refuse *more* than strictly necessary rather than less, each with a September review date.
- One caveat, updated 2026-09-01: the branch **has now been pushed** to the repository owner's
  GitHub (`phase-2`). The continuous-integration system has still never run on it — the first CI
  run happens when the owner opens the `phase-2 → dev` pull request. Until then every number above
  comes from local runs recorded in the ledger.
## Where to look
- Release notes (technical, cumulative): `docs/releases/phase2-slice1-release-notes.md`
- Remaining plan for Phase 2: `docs/phase2-remaining-plan.md`
- Contracts (what the API promises): `docs/specs/phase2-contracts.md`
- Design decisions: `ADR/` (0037–0041 cover Phase 2)
- Lessons learned: `.harness/learned/experiences/`, `docs/dreams/`
