# Enterprise Customer Support Agent — progress overview

*Written 2026-08-29, last updated 2026-09-05, in plain language, for anyone who needs to explain or follow the project. The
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
publish a version safely. An agent can be taught from everything Phase 2 set out to cover: pasted
text and Q&A pairs, **uploaded files** (virus-scanned, with their text extracted inside an
isolated, resource-limited process) and **whole websites** (fetched safely, kept in sync as dated
snapshots, re-checked automatically), all turned into searchable knowledge by a background worker
that survives crashes and restarts. There is a **screen for all of it** — upload, search, filter,
bulk actions, storage bars, per-page failures and a preview that says plainly which version the
agent is actually using. **Phase 2 is complete.** Since then the work has been on the project's own
trustworthiness: the checker that decides whether a task is "done" now *enforces* rules it used
to merely ask for, and the continuous-integration system — which had never once run to the end
on this branch — is now **green across every job**. What the agent still cannot do is answer a
customer's question in a chat; that is Phase 3, which starts once the owner merges this branch.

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

## Update — 2026-09-05: the harness enforces what it used to ask for, and CI is green

This update is not about the product. No feature changed — the one edit a dashboard user could see
is a four-pixel floor on the storage bar, described below, and it fixes a rendering defect rather
than adding anything. The update is about the two things that decide whether the numbers in this
document can be believed: the project's own checker, and the continuous-integration system. Both
were owed work from the Phase 2 close, and both were done in one batch — approved on the evening
of 2026-09-04, finished the next afternoon, roughly seventeen hours of wall-clock time of which
about twelve were working time (the laptop went to sleep overnight and killed the running agents
several times; the rest of the batch ran with sleep disabled).

**The checker now enforces, rather than asks (the "analysis before change" batch, shipped).** Every
task in this project carries a written analysis — what will change, which files, how risky — that
is supposed to be written *before* the first line of code. Until now the checker only asked that the
analysis exist. It now proves, from git history, that the analysis was recorded before the first
implementation commit; that the files the analysis predicted are the files the commits actually
touched; that the risk level claimed is not understated; that a task recording a defect names the
exact test that reproduces it; and that the proof identifiers in a task's risk record, its
review sidecar and the contract document all agree. A malformed analysis is reported as such.
The fifteen live tasks written before these rules existed are marked as *predating* them rather
than quietly waved through (the sixteenth, TASK-0003, was abandoned by design and carries no
mark); on those 15 tasks the mark surfaces as a warning, so the history is honest about what was
and was not checked at the time.

**"Cosmetic" is now decided by machine, and it took six rounds to get right.** Some edits — a
comment, whitespace, the text inside a button — should not force a full analysis. Deciding
whether an edit is *only* that means reading code well enough to tell a comment from code, and in
JavaScript one character, `/`, can begin a comment, a division or a pattern depending on what
came before it. The classifier went through **six independent review rounds**, and each round
found exactly one more case it misread. The sixth round closed the class instead of the case: the
tool no longer tries to decide what the slash means. It reads the file both ways, and if the two
readings disagree about what is ignorable, it refuses to call the edit cosmetic at all. That
refusal has two accepted costs (a small number of genuinely cosmetic edits will be sent through
the full analysis), both recorded as decisions. Text inside string and template literals is
*never* cosmetic; the owner also ratified that a task's own attestation records may ride along
with a cosmetic change without changing its tier.

**CI ran to the end for the first time, and had been lying by omission.** Before this batch the
continuous-integration system had never got past its first job on this branch — a stale reference
to a test the fix programme had deleted stopped it cold, so CI had never been evidence of
anything. Getting it green took three throwaway probe runs and two waves of fixes: the first probe
produced 31 failures in seven classes (among them a database job that was migrated but never
seeded; macOS-only temporary-directory paths baked into tests; a resource-limit fact that is only
true on Apple hardware; a real bug in how older Pythons compare internationalised domain names,
fixed in the code, not the test; a timing assertion that assumed a fast machine). The second probe
found the most important thing of the batch: **the test step had been passing even when a test
failed.** The step piped the test output through a logger, and the way the shell treats a pipeline
meant only the logger's success was reported. Every workflow now declares its shell explicitly and
a structural test pins that declaration so it cannot be quietly removed again. The same probe
turned a supposed flake into a bug: the storage bar for a workspace holding 4 KB against a 1 GiB
quota drew a fill 0.0046 pixels wide — zero, once rounded — so the browser test reported it
"hidden"; locally, leftover bytes in the developer database had masked it. The bar now has a
four-pixel floor. The third probe ran the full browser suite in CI: **69 of 69, green, the first
time ever.**

**CI now proves what it actually runs.** Some of a task's proofs need real infrastructure (a
database, a browser). The checker can now *delegate* those proof kinds to the CI jobs that provide
that infrastructure and report them as delegated rather than either failing or pretending; it
refuses to do so while writing to the ledger, so delegation can never be recorded as a local
result. Playwright runs now clean up after themselves (the shared test database had accumulated
755 leaked sources from earlier runs, pruned by hand twice before the clean-up was automated).

**The re-gate.** After the batch merged, all 15 live tasks were re-gated at `79176ac`, one task per
foreground run of about six minutes each — background runs were being killed for low memory. Two
tasks needed a second attempt (TASK-0004's browser gate, TASK-0015's live-stack timing tests),
both of a shape already registered as a known limitation, and both passed cleanly the second time.
The checker's final word: **exit 0, 0 blocking findings, 34 warnings** (9 accepted limitations, 15
"analysis predates the rules" marks, 8 "commit chain not reproducible from a single rule" reports,
2 pre-existing). Checkpoint 006 is `ec04b1c`.

**Numbers at this checkpoint (2026-09-05, harness batch complete):** 2,762 automated backend
tests passed locally (one macOS-only test skipped), up from 2,062; 257 frontend unit tests, up
from 253; 69 of 69 browser end-to-end tests; 15 of 15 live tasks re-gated at `79176ac`; 0 blocking
findings. In the batch's own accounting: 179 commits on `phase-2` between the Phase 2 close
(`64ef3d8`) and checkpoint 006 (`ec04b1c`), of which the code work (to `37588e4`) touched 108
files, +14,081 / −493 lines; 51 agents across 9 orchestrated workflows; every unit shipped as a
failing test first, then the fix, reviewed by someone other than its implementer. **And, for the
first time, an independent number:** pull request #1 (`phase-2 → dev`, head `ec04b1c`) shows every
check green — the harness check three times over, 2,760 backend tests passed on CI's own
containers in 6m14s, the frontend checks, and the browser suite 69/69 in 4m15s.

**What this batch taught.** Three lessons worth stating plainly. A CI system that has never
failed is not evidence of anything — it has to be seen failing, then fixed, before green means
something. When a review keeps finding "one more case", the answer is not a seventh patch; it is
to remove the decision the tool keeps getting wrong. And the record of what was proven must
live with the thing that was proven: an earlier close wrote the "current state" file *after*
re-gating, which invalidated every gate it described — this time the re-gated commit is recorded
in the checkpoint log, and the state file was left alone.

## Pending

### The one act outstanding: the owner's merge

Phase 2 is complete, re-gated, pushed, and green in CI. The only thing left before Phase 3 is
for the repository owner to merge `phase-2` into `dev` — and it must be done from the command
line, not with GitHub's merge button:

```
git checkout dev && git merge --ff-only phase-2 && git push origin dev
```

The reason is mechanical, not ceremonial: every proof in the ledger is stamped against a specific
commit. GitHub's squash, merge and rebase buttons all mint a *new* commit, which would invalidate
every gate the batch just re-stamped. A fast-forward keeps the exact commits, and the proofs with
them.

### Recently completed steps

| Step | Status |
|---|---|
| TASK-0013 File journey in the UI | done 2026-08-29 |
| TASK-0014 URL security kernel | done 2026-08-29 |
| TASK-0015 URL snapshots and sync | done 2026-08-30 |
| TASK-0016 Corpus management UI | done 2026-08-31 — Phase 2 complete |
| Harness batch (analysis-before-change, cosmetic tier, CI truth) | done 2026-09-05 — re-gate green, PR #1 all checks green |

### Later phases (not started)
- **Phase 3 — Playground and conversation runtime (next: TASK-0017 onwards).** Actually answer
  questions in the browser with citations, streaming and memory. Its entry blocker — which
  embedding provider to use in production — is resolved and built. Phase 3 begins with a design
  pass (the project's design protocol, `HARNESSED_LOOP.md`, re-entered for a genuinely new
  capability) and a short hardening step before the first feature task.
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
- Since 2026-09-05, the checker also proves that a task's written analysis came *before* its
  first code commit, that the files it predicted are the files that changed, and that a "cosmetic"
  edit really is one — refusing to decide when it cannot be sure rather than guessing.
- The caveat that stood here from 2026-08-30 to 2026-09-05 — "the continuous-integration system
  has never run on this branch" — is closed. The branch is pushed, pull request #1 (`phase-2 →
  dev`, head `ec04b1c`) is open, and **every check is green** for the first time. Before this batch
  CI had never got past its first job, and when it finally ran, its test step turned out to have
  been reporting success regardless of the result; both are fixed, and the second is pinned by a
  test so it cannot return unnoticed. The numbers above now have two sources — the local ledger
  and an independent CI run — and they agree.

## Where to look
- Release notes (technical, cumulative): `docs/releases/phase2-slice1-release-notes.md`
- Remaining plan for Phase 2: `docs/phase2-remaining-plan.md`
- Contracts (what the API promises): `docs/specs/phase2-contracts.md`
- Design decisions: `ADR/` (0037–0041 cover Phase 2)
- Lessons learned: `.harness/learned/experiences/`, `docs/dreams/`
