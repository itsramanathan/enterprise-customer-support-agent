# Enterprise Customer Support Agent — progress overview

*Written 2026-08-29 in plain language, for anyone who needs to explain or follow the project. The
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
safely, with per-workspace storage limits and automatic clean-up of half-finished uploads — and,
as of today, **learn from those files**: they are virus-scanned and their text is extracted inside
an isolated, resource-limited process before the agent is trained on it. What it cannot do yet is
show an upload screen, learn from websites, or answer customer questions in a chat — those are
the next four steps of Phase 2 and the later phases.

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

### Phase 2 so far — teaching the agent (in progress: 3 of 7 remaining steps done)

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

**Numbers at the last checkpoint (2026-08-29, TASK-0012 complete):** 1,413 automated backend
tests (run with the worker, scheduler and reconciler live, plus a real ClamAV scan of the EICAR
test file), 99 frontend unit tests, 45 browser end-to-end tests (plus 6 run headed), 11 of 11
tracked tasks gated, 0 blocking findings in the project's own mechanical checker.

## Pending

### Rest of Phase 2 (four steps, in order)

| Step | What it delivers | Why it matters |
|---|---|---|
| **TASK-0013 File journey in the UI** *(next)* | Drag-and-drop upload, file rows with scan status, download, storage bars, and a preview that clearly labels "latest" vs "what the agent is using now". | Makes file knowledge usable by non-technical builders — today the upload and its scan status are reachable only through the API. |
| TASK-0014 URL security kernel | The safe way to fetch web pages: pinned connections, redirect rules, robots.txt limits, no way to reach internal networks. | Prerequisite for learning from websites without creating a security hole. |
| TASK-0015 Web page snapshots and sync | Crawl a site into page versions, re-sync manually or nightly, only re-process what changed. | Keeps website knowledge current at low cost. |
| TASK-0016 Corpus management UI | Add/edit URL sources, search and filter, bulk train, re-enable, see per-page failures. | Day-to-day management of a large knowledge base. |

Phase 2 is finished when all four are complete, verified and gated. Before TASK-0013 starts, a
short harness-maintenance batch is owed: registering the handful of one-off test flakes seen
during the last two re-gates as known limitations, and the remaining "analysis before change"
harness steps.

### Later phases (not started)
- **Phase 3 — Playground and conversation runtime.** Actually answer questions in the browser
  with citations, streaming and memory. One open decision (which embedding provider to use in
  production) must be made before this phase.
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
- Known gaps are registered openly with a review date rather than hidden.

## Where to look
- Release notes (technical, cumulative): `docs/releases/phase2-slice1-release-notes.md`
- Remaining plan for Phase 2: `docs/phase2-remaining-plan.md`
- Contracts (what the API promises): `docs/specs/phase2-contracts.md`
- Design decisions: `ADR/` (0037–0041 cover Phase 2)
- Lessons learned: `.harness/learned/experiences/`, `docs/dreams/`
