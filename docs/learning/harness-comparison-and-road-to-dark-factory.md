# Harnesses compared — and the road from this one to a self-improving "dark factory"

*Written 2026-08-29. A learning document for the project owner. It places this repository's
home-grown harness next to the other kinds of harness in use today, explains what each is
optimising for, and lays out the concrete steps from where this harness is (a rigorous
human-orchestrated loop) to where a StrongDM-style software factory is (no human writes or reviews
code; humans write specs and scenarios and watch scores). §§7–15 are the research groundwork: a
formal model of the harness as ⟨S, Π, E, M, G⟩, a five-level taxonomy of harness learning, research
questions, metrics computable from this repository's own ledger and transcripts, an experimental
protocol, instrumentation to add now, related work, threats to validity, and a publication roadmap.
Sources are listed at the end; claims about other systems are attributed to those sources.*

---

## 1. First, a vocabulary: what "harness" means here

A **harness** is everything around the model that decides how it plans, acts, sees, remembers and
is judged: prompts, tools, memory, orchestration, and — the part that matters most for autonomy —
the **evaluator** that says whether the work is done. Lilian Weng's framing: the harness "orchestrates
execution and decides how the model thinks and plans, calls tools and acts, perceives and manages
context, stores artifacts, and evaluates results." Ben Dickson's shorter version: "Agent = Model +
Harness."

Two different things get called a harness and it helps to separate them:

- **The agent runtime** — Claude Code, Codex, Cursor, Aider, OpenHands, SWE-agent, mini-swe-agent:
  the loop that turns a prompt into tool calls and edits. These compete on the agent–computer
  interface (SWE-agent's ACI took a frozen GPT-4 from 11% to 18% on SWE-bench Lite by changing only
  the interface), on context handling, and on the inner verify-fix loop.
- **The governance layer** — what sits *above* the runtime and decides whether the output is
  accepted: CI, review, evals, scenarios, ledgers. This repository's `.harness/` is almost entirely
  this second thing. It does not replace Claude Code; it tells Claude Code (and its subagents) when
  they are not done.

Dan Shapiro's five levels give the ladder: spicy autocomplete → pair programming → agent does the
task, human reviews → agents do most work with human spot-checks → the **dark factory**, where "no
human even looks at the code." StrongDM's manifesto is the reference implementation of the last
level: "Code must not be written by humans. Code must not be reviewed by humans."

## 2. The harnesses side by side

| Harness | What it optimises | How "done" is decided | Memory / learning | Human role | Where it is weak |
|---|---|---|---|---|---|
| **Agent runtimes** (Claude Code, Codex, Cursor, Aider, OpenHands, SWE-agent) | One task at a time, inner loop speed, tool ergonomics; `CLAUDE.md`/`AGENTS.md` as a behavioural spec | The agent's own tests and the human's review; benchmarks (SWE-bench, Polyglot, Terminal-Bench) for the vendor | Session memory, project instruction files, sometimes auto-memory | Prompts, reviews every diff (Levels 2–3) | The implementer grades itself; "having the agents write tests only helps if they don't cheat and `assert true`" (Willison) |
| **Benchmark harnesses** (SWE-bench, Claw-SWE-Bench) | Comparable scores; the harness is "a controlled experimental variable" | Hidden tests written by humans before the run | None across tasks | Author tasks and tests | Measures a fixed task set, not a living codebase; "stop comparing LLM agents without disclosing the harness" |
| **This repository's harness** (`.harness/`, `tools/harness/`, `tests/invariants/`) | Correctness and provenance of a *living* codebase under many short-lived implementers; institutional memory | A git ledger: three gates with provenance, an independent reviewer's verdict bound to a diff, risk claims each mapped to a proof that must fail before the fix and pass at HEAD, universally quantified invariants; status is *derived*, never typed | `EXP-*` (mistake → root cause → rule → required check), `INV-*` with `last_verified_sha`, skills, sanctioned exceptions with review dates | Owner sets direction and roles; an orchestrating model plans/reviews; implementers build; the human still reads reports and steers | Ceremony (re-gates, YAML quirks); evaluator and implementer share one environment; no holdout — the orchestrator writes the claims *and* judges them; no automatic loop that improves the harness from its own traces |
| **StrongDM "Software Factory" / Attractor** | Throughput of *specified* software with zero human code or review | **Scenarios as a holdout set**: behavioural scenarios kept outside the codebase, hidden from the agent, run against the live system through **Digital Twins** of Okta/Jira/Slack/Google; the agent "iterates until it converges" | The spec (NLSpec, ~6–7k lines of structured natural language) and the scenario suite are the memory; the code is treated "like an ML model snapshot: opaque weights whose correctness is inferred exclusively from externally observable behavior" | Write and refine specs, curate scenarios, build twins, watch scores; "if you haven't spent at least $1,000 on tokens today per human engineer, your software factory has room for improvement" | Cost; spec quality becomes the bottleneck; accountability ("no human reviewed the code… Existing legal frameworks assume someone, somewhere, looked at the work" — Stanford CodeX); probabilistic evaluation |
| **Self-improving harnesses** (Self-Harness, Darwin Gödel Machine, AlphaEvolve, GEPA) | The harness *itself* as the object of optimisation | An external evaluator with regression protection: an edit that "fixes the target edge case but breaks a previously passing task… is rejected"; evolutionary selection keeps only fitter variants | Execution traces mined into "verifier-grounded failure patterns"; every edit is "a file-level, falsifiable claim" verified next round | Design the evaluator and the editable surfaces; keep "the runs directory, tracer, verifier, and LLM configuration read-only" | Reward hacking ("optimizes whatever signal it is given"), diversity collapse, slow or ambiguous evaluators; "the evaluator and permission control should likely sit outside the loop" (Weng) |

Three observations fall out of the table.

1. **This harness already has what most runtimes lack: an evaluator that cannot be argued with.**
   Derived status, fail-closed gates, reviewer ≠ implementer, RED-before-GREEN proven at the parent
   commit, universal invariants. The project's own history shows why this matters — every serious
   defect was caught by re-running claims, never by reading reports.
2. **What it lacks relative to StrongDM is the holdout.** Here the orchestrator writes the risk
   claims, maps them to test names, then reviews the tests. The implementer cannot see the
   scenarios' *answers*, but the same mind wrote the questions and grades them. StrongDM's move is to
   make the ground truth external to both — scenarios the agent never sees, run against twins of
   the real world — so the agent can neither game nor over-fit them.
3. **What it lacks relative to the self-improving systems is a closed loop on the harness itself.**
   Lessons here become `EXP-*` records that a human-in-the-loop reads (`retrieve.py` pulls them into
   the next task's prompt). Nobody mines the transcripts automatically, proposes a harness edit,
   and tests that edit against a regression set. The memory accumulates; the harness does not evolve.

## 3. Where this harness stands — honestly

**What it does that StrongDM's public description does not.** StrongDM validates behaviour; this
harness also validates *process provenance*: which commit a proof passed at, who reviewed what
range, whether a test was weakened after it was written, whether a category of code (jobs, queues,
tables) has any universal property proven over it at all. For regulated or security-sensitive
software, that provenance is the answer to the Stanford question "trusted by whom?" — the ledger
is the audit trail a dark factory will need and StrongDM's writeups do not describe.

**What it does that it should stop doing by hand.** Ten full re-gates after a docs commit; the
orchestrator hand-restoring comments a tool stripped; quoting shas; manual worktree setup for
RED proofs; re-sending crossed orders. None of this is the model's intelligence at work — it is
the harness being operated by a human where it should operate itself.

**What changed on 2026-08-29 (TASK-0013/0014 session).** Three of those hand-operated surfaces
became machinery, and it is worth being precise about how much:

- **An observation layer now exists.** `tools/controlplane/` (design: `docs/controlplane/design.md`)
  is a read-only observer over `.harness/` and git. Its contribution is not the HTML; it is the
  three-way labelling — `claim` / `observed` / `verified` — with `unavailable` plus a reason for
  everything else. That is the first artefact in this repo that makes "what do we actually know,
  and at which HEAD?" a *computed* answer rather than a reading exercise. It found 22 doc/
  implementation discrepancies on its first reconnaissance pass.
- **Work decomposition became a ledger object.** `TASK-NNNN.subtasks.yaml` sidecars plus written
  briefs in `.harness/briefs/` gave each subtask owned paths, proofs, status, an assigned model and
  a plain-language summary — twelve of them across two concurrent tasks, each in its own worktree.
  Dispatch is no longer prose in a transcript; it is a record the control plane can read.
- **Stall detection is automated.** `endgame-0014` sat for ~4 h holding an uncommitted gate record
  and nobody noticed, because silence looks identical to work. The control plane now flags an
  uncommitted record and a quiet worktree. This is a real (if small) instance of the harness
  learning from its own failure inside one session.

**What is still hand-operated.** The honest list is shorter but not short. **Re-gate batches** are
still a human deciding to run 27 gates in an order that turned out to be wrong (see §10.1's
gate-re-stale metric — half of them were avoidable). **Reviewer dispatch** is manual: a human
chooses which subtask gets an independent Opus reviewer and when, and reads the verdict. **The
attestation policy** — which paths re-stale which gates — is a hand-maintained allowlist that was
widened by owner decision twice this session (`91f4fac`). And the control plane still only
*observes*: it cannot dispatch, gate, or refuse.

**The level it is at.** Still between Shapiro's levels 3 and 4, but the ceiling moved: agents do
nearly all of the work, a model reviews *every subtask independently*, and a machine now watches
the factory — but a human still reads every verdict, decides every design revision, sequences every
batch, and can be (and was) misled about which side of a discrepancy was true. The fastest single
step up is unchanged and is not more automation of implementation; it is moving the evaluator
outside the loop.

**What TASK-0015 (2026-08-30) caught, and what it missed, on the same machinery.** This task
touched no new observation-layer code — the value came from the existing checks firing on new
surfaces, plus one gap the ledger itself created:

- **The mutation-surface check's applicability is data-derived, and that data can lag the code
  it governs.** `risk verify` reads the task record's own `commits` field to decide which proof
  files were touched in-task; the endgame ran verify *before* that field was filled, got a clean
  pass, then filled it as a separate step and silently armed a check that had been vacuously
  satisfied the whole time. Re-running found 35 hard errors that had been latent, not new — the
  checker never lied, but a pass measured against an incomplete record and a pass measured against
  a complete one look identical (`EXP-0026`). This is the same shape as §5.3's "vacuity is
  failure," one layer up: this time the vacuity was in the record the checker trusted, not in the
  checker itself, and nothing before this session had exercised commits-list-empty-at-verify-time.
- **The behavioural-pairing rule (fix 12b, `EXP-0020`) held on a second structural invariant.**
  §14.12's new egress exemption (`INV-NET-0002`, one adapter, one construction site, no
  redirects, no ambient proxy trust) needed both halves proven — a structural scan
  (`test_outbound_fetch_single_egress`, `test_knowledge_path_offline`) and a behavioural
  counterpart that actually constructs the adapter and asserts its client's real settings
  (`test_the_adapter_is_constructed_only_from_settings`,
  `test_the_client_does_not_follow_redirects_or_trust_the_ambient_env`) — and both were written
  in the same commit rather than one arriving after a gate objection, which is exactly the
  discipline `EXP-0020` was written to install.
- **A genuine read-then-write atomicity gap surfaced in new code, not old.** `copy_chunks_by_reference`
  — the differential-reuse fast path — read the previous snapshot's chunk ordinals and wrote new
  rows without serialising the two, so two concurrent syncs of the same source could collide on
  ordinal. RED at `d75428f`, fixed by serialising per target snapshot at `da5ccb5`; the same class
  §5.14 already names as an *unclosed* limit of `test_read_then_write_atomicity` (one call-graph
  hop) — this instance was caught by a subtask-level concurrency test the harness does not (yet)
  derive automatically, not by the atomicity invariant itself.
- **A route registered under the wrong name defeated the safeguard meant to catch exactly that.**
  `POST .../knowledge/sync` worked for every caller, but the service's own route inventory —
  the source `test_route_authz`/`test_discovery_matches_declaration` read to know a new route
  exists at all — recorded it under a shortened path that no caller ever used. Every test that
  called the real address passed the whole time; only a check that walks the *declared* inventory
  itself, rather than calling the route, could see the mismatch, and nothing in that subtask had
  been checking the inventory instead of the endpoint. Registering the route in exactly one place
  and adding that check closed it — the same "declaration text, not resolvability" lesson `EXP-0023`
  drew about dependencies, reappearing on routes.
- **A dev-extra dependency gap that no non-browser check could ever see.** `httpx`, `pydantic` and
  `starlette` were imported on the application's entry-point path but declared only in the `dev`
  extra (or arrived transitively). pytest, mypy and the invariants all run inside an environment
  where the dev extra is installed, so every one of them passed; only the headed browser proof
  against a freshly rebuilt, production-shaped image could observe the boot failure (`EXP-0023`).
  This is a coverage class the harness had no check for at all before this session — declaration
  text now beats resolvability by design, but it took a browser test finding a boot crash to
  motivate writing that check.
- **Coordination friction between parallel subagents cost provenance, not correctness.** Two
  subtasks (`.6`, `.7`) shared one worktree with overlapping uncommitted work; a bulk `git add -A`
  in `.7` absorbed eleven of `.6`'s files into `.7`'s commit. The code was right and the tests
  passed — nothing the developer_loop or agentic_loop gates check was wrong — but the ledger's
  answer to "which review covered this file" became wrong until the sidecar recorded the true
  ownership by hand (`EXP-0024`). No mechanical guard caught this; the discipline (stage by path,
  never by time, in a shared worktree) is still a manners rule, not a check, which is exactly
  §5.14's honest-limits list one entry longer.

**Evidence added by TASK-0016 (2026-08-31).** The by-hand list above gained fresh instances,
each a candidate for mechanisation: the orchestrator relayed crossed rulings between agents
whose messages raced (three integration pings naming three moving shas — resolved only
because the subtask checked ancestry before acting); two implementers idled hours awaiting
their own backgrounded verification, and the recovery was the orchestrator polling worktrees
and taking verification over; the phase-wide re-gate ran as hand-chunked foreground calls
after the environment reaped three background drivers; and the ledger's hand-maintained
`commits:` field produced three successive mechanical failures (empty, metadata-polluted,
unordered) before the first-parent rule was discovered — the checker knew the rule all
along and told nobody until asked. Against that: the same session produced the two-writer
invariant amendment proven non-vacuous in three directions by two different agents, a
fixture-fidelity defect caught because a *correct* predicate refused a lying seeder, and an
unprompted retraction of an inference reported as measurement. The gap this factory still
has is not judgment; it is that its judgment runs on rails a human lays down turn by turn.

## 4. The road to a self-learning, self-improving factory

Ordered so each step is useful on its own and makes the next one possible. Each names the
concrete artefact to build in *this* repository.

### Step 1 — Make the environment disposable (removes the biggest tax)
Every "flake" in this project's history was two processes sharing one Postgres, one blob root, one
clock. StrongDM's twins exist for the same reason: "validate at volumes and rates far exceeding
production limits… without hitting rate limits, triggering abuse detection, or accumulating API
costs."
- Per-session compose project (`COMPOSE_PROJECT_NAME=<session>`), per-session database and blob
  volume, brought up by the launch prompt and torn down by session-end.
- A twin for the one external dependency Phase 3 introduces (the embedding provider) — a
  deterministic HTTP server built from its public API, the way StrongDM built theirs.
- Payoff: implementer and reviewer run concurrently; gates can run in parallel; no more
  "who else is writing to this table?"
- **Partially done (2026-08-29).** Twelve subtasks ran in twelve git worktrees, registered in
  `factory.yaml` and watched by the control plane, which is the *tree* half of disposability. The
  *environment* half did not follow and cost real hours: `EXP-0016` records five distinct worktree
  traps in one task (the editable install resolving the main checkout, a missing `.env`, npm not
  installed, compose port collisions), and `EXP-0021` records the operator's exported shell
  variable leaking into a gated subprocess. A worktree is not a disposable environment until the
  compose project, database, blob root and shell are disposable with it.

### Step 2 — Turn the risk YAML into a holdout scenario suite
Today `TASK-NNNN.risk.yaml` claims map to test node ids the implementer writes. Move one layer out:
- Keep the claims. Add **scenarios** — natural-language, black-box, run against the live stack
  through the API and browser only (the `knowledge-files.spec.ts` journey is already this shape).
- Store them where the implementer's fence can never reach (`scenarios/` owned by the orchestrator,
  excluded from every dispatch), and run them **after** the group reports, before review.
- Grade probabilistically where StrongDM does (satisfaction over N runs) and deterministically where
  this codebase can (HTTP status, DB rows, audit rows).
- Payoff: the implementer cannot over-fit; the reviewer's grep-test-names step becomes a scenario
  score.

### Step 3 — Close the loop on the harness itself (Self-Harness in miniature)
This is the step that changes the harness from "remembers" to "improves."
- **Weakness mining.** A nightly job renders the session transcripts (the converter already exists),
  clusters failures into "verifier-grounded failure patterns" — the way readers in this project
  found the pinned-clock, backdated-row and PYTHONPATH classes — and writes candidate `EXP-*`
  records with `required_check` filled in.
- **Bounded proposal.** An agent may edit only an explicit list of harness surfaces: launch-prompt
  templates, dispatch brief templates, `_discovery.py` rules, invariant test files, `check.py`
  finding kinds. The ledger, `gate.py`, `review.py`, `risk.py verify` and the scenario suite are
  **read-only to it** — Weng's rule that "the evaluator and permission control should… sit outside
  the loop."
- **Validation with regression protection.** Every proposed edit is a RED/GREEN pair against the
  harness's own test suite (`tests/harness/`, 600+ tests already) plus a replay of the last N task
  endgames; an edit that fixes the mined weakness but breaks any previously passing check is
  rejected — Self-Harness's third stage.
- **Falsifiable claims.** Each accepted edit records the prediction it makes ("the next task will
  not produce a crossed-order retry") and the next task's transcript is checked against it —
  `times_prevented` on `EXP-*` finally gets written by a machine.
- Payoff: the imperatives in the learning checklist stop being prose a human must remember (there
  are 26 of them as of 2026-08-29, six added by a single session — the growth rate is itself the
  argument for mining them mechanically).
- **Nothing here is built yet.** The stall detector is the nearest thing: one failure mode observed,
  one detector written, in-session. That is the *shape* of weakness mining performed by hand once.

### Step 4 — Spec as control plane
StrongDM's bottleneck moved "from implementation speed to spec quality." This repository's
equivalents are `docs/specs/phase2-contracts.md` (frozen, amended by dated sections) and the ADRs.
- Give every amendment the NLSpec shape: precise enough that a dispatch brief can be generated from
  it rather than written by hand; every "MUST/NEVER" line in a spec section becomes a scenario or
  an invariant automatically, or is flagged as unverified.
- The launch prompt becomes derived from the plan + spec + ledger state, not hand-written per task.
- Payoff: the human's work moves to the spec and the scenarios — the two things StrongDM says
  humans still do.
- **Begun, from the wrong end (2026-08-29).** The control plane is the *observability* half of a
  control plane: it reads the spec-and-ledger state and renders it, labelled by epistemic kind. It
  does not yet close anything — no brief is generated from a §-numbered MUST, no MUST is
  automatically flagged as unverified. The subtask sidecar is the missing link's other half: briefs
  were written by hand this session, but they were written into a *schema*, which is what a
  generator would target. The concrete next artefact: parse §14's MUST/NEVER lines and diff them
  against `INV-NET-0001` plus the 27 risk claims — anything unmatched is unverified.

### Step 5 — Remove the human from the loop, keep the human in the ledger
Only after 1–4 hold for several tasks:
- Let the orchestrator dispatch the next task on its own when `check` is 0 blocking and the
  scenario score is at threshold; page a human only on a **regression** in the scenario suite, a
  new sanctioned limitation, or a spec ambiguity the agent flags.
- Keep every decision, verdict and gate in the ledger: this is the accountability record the dark
  factory literature says is missing. "Trusted by whom?" is answered by "by this provenance."
- Payoff: Shapiro level 4–5 with an audit trail; the $1,000/day question becomes a budget line
  rather than a leap of faith.

## 5. What to keep from this harness no matter what

Some of what was built here is *ahead* of the factory literature and should survive any
migration:

- **Status derived from evidence at a commit** (`verified ⇒` all gates pass at HEAD; `complete ⇒` +
  reconciliation). Neither StrongDM's manifesto nor the self-improving-harness papers describe
  provenance this precise.
- **The amendment classifier** — a test that was weakened after it was written is refused, and a
  declaration cannot rescue it. This is the anti-`assert true` mechanism at the *history* level.
- **Universal invariants with non-empty discovery and negative fixtures** — StrongDM's scenarios
  test behaviour; invariants test *shape* (every route audited, every table tenant-scoped, no
  bytes-typed insert). A factory needs both.
- **Applicability fields on memory** (`preconditions`, `expires_when`) — the one honest answer to
  "when does this rule stop being true," which most memory systems never ask.
- **Sanctioned exceptions with regression checks** — known gaps that report when they get fixed by
  accident.

## 6. Risks specific to going darker

- **Reward hacking moves up a level.** When the harness edits itself, the thing it can game is the
  evaluator. Keep the scenario suite and the gate tools outside the editable surface; rotate a
  fraction of scenarios the agent has never seen.
- **Diversity collapse.** Evolutionary loops "exploit known high-reward patterns"; keep a human
  review of *what the harness changed about itself* even after code review is gone.
- **Accountability.** Decide now who signs the ledger for a release nobody read. The provenance
  exists; the signature does not.
- **Cost.** StrongDM's $1,000/day is a signal of parallelism, not a target. This project's most
  expensive hour was ten sequential re-gates; parallel, disposable environments cut that before
  any token is spent on more agents.

## 7. Self-learning, precisely — a formal model of this harness

The sections above describe self-*improvement* (the harness editing its own code and prompts). A
research-grade treatment needs the weaker and more tractable notion first: **self-learning** —
experience from one task changing the behaviour of the next task *without* changing the harness
code. This project already does a primitive version of it; the value of the formal model is that it
says exactly which loop is closed, which is open, and what to measure.

### 7.1 The harness as a system

Write the harness at task *t* as a tuple

**H_t = ⟨S, Π, E, M_t, G⟩**

- **S** — the *specification*: contracts (`docs/specs/phase2-contracts.md` + dated amendments),
  ADRs, the plan. Human-authored. Changes only by a dated amendment.
- **Π** — the *policy*: everything that shapes what the models do — `CLAUDE.md`, launch-prompt
  templates, dispatch-brief templates, role definitions (orchestrator plans/reviews, implementers
  build), the review recipe.
- **E** — the *evaluator*: `check.py`, `gate.py`, `review.py`, `risk.py verify`, the invariant suite,
  the proof runner. E decides *done*. It is the only component whose verdict cannot be argued with.
- **M_t** — *memory* at time *t*: `EXP-*`, `INV-*`, skills, sanctioned exceptions, the ledger's
  review notes, the dream retros, and the human-side notes (`MEMORY.md`).
- **G** — *governance*: who may change what. Today: humans change S; the orchestrator changes Π
  and M with human approval; only humans (with a RED/GREEN pair and review) change E.

A task is a function of the tuple and a model:

**outcome_t = Run(H_t, model, task_t)** producing a trace τ_t (transcripts, commits, gate
evidence, verify results, review notes).

### 7.2 The three learning operators

Self-learning and self-improvement are three distinct operators on the tuple:

| Operator | Updates | Input | Present in this project? | Validation today |
|---|---|---|---|---|
| **L_M** (memory learning) | M_t → M_{t+1} | trace τ_t | **Yes, manual**: the orchestrator writes `EXP-*`/`INV-*` after each task; `retrieve.py` injects them into the next task | `verify_experience.py` (retrievable?), `check.py` (proof liveness, staleness) — but no check that a record *changed behaviour* |
| **L_Π** (policy learning) | Π → Π' | τ_t + M_{t+1} | **Yes, manual**: each launch prompt's "Discipline" block is the previous task's lessons; dispatch briefs gained node-id mapping, `TMPDIR`, per-test queues, "no enum" over time | None mechanical; a human decides |
| **L_E** (evaluator improvement) | E → E' | mined failure patterns of E itself | **Yes, manual, gated**: the 18 harness fixes, fix 17/18, the `(kind, queue)` classifier workaround | RED/GREEN + review + `tests/harness/` (600+ tests) |

The distinction that matters for research: **L_M and L_Π are safe to automate first** because
their failure mode is *worse advice*, caught by E. **L_E is the dangerous one** because its failure
mode is *a more lenient judge*, which nothing above it catches — hence Weng's rule that the evaluator
must sit outside the loop, and this project's rule that E changes only through the same
RED/GREEN/review path as product code.

### 7.3 What "the loop is closed" means, formally

A learning loop is *closed* for operator L when three things hold:

1. **Signal** — a machine-readable trace τ_t exists and is retained (transcripts, ledger, evidence).
2. **Update** — L produces a change from τ_t without a human authoring it.
3. **Attribution** — a later trace τ_{t+k} can be checked against the prediction the update made
   ("this rule will prevent X"), and the record's credit (`times_prevented`) or discredit is written
   by a machine.

Scoring this project honestly: signal **yes** (every session is a JSONL transcript; the ledger is
git); update **partial** (records are written by the orchestrating model, prompted by a human);
attribution **no** (`times_prevented` is 0 on every record; nobody measures whether an `EXP` fired).
The loop is therefore *open at the attribution step* — the same gap the Self-Harness paper closes
with "every edit is a file-level, falsifiable claim" verified next round.

## 8. A taxonomy of harness learning levels

To position work (this project's and others') on one axis, five levels, each strictly containing
the previous:

| Level | Name | What changes between tasks | Who authors the change | Example |
|---|---|---|---|---|
| L0 | Stateless | Nothing | — | A bare agent runtime on a benchmark |
| L1 | Instructed | Π (by hand) | Human | `CLAUDE.md`, `AGENTS.md`; StrongDM's NLSpec edits |
| L2 | Remembering | M (by hand or model, human-approved) | Human + model | **This project today**: `EXP-*` written per task, retrieved into the next |
| L3 | Self-learning | M and Π, from traces, with machine attribution | Model, gated by E | Self-Harness's weakness mining → bounded proposal → regression validation, applied to prompts/memory |
| L4 | Self-improving | E's *implementation* (rules, discovery, runners), with an outer evaluator | Model, gated by an outer E' and human sign-off | DGM / AlphaEvolve loops where the harness code is the genome |
| L5 | Self-governing | G (who may change what), spec S proposals | Model proposes, humans ratify | Not demonstrated anywhere credible yet; the dark-factory literature's open question ("trusted by whom?") |

Two claims this taxonomy lets us make cleanly: (a) StrongDM operates at **L1 on Π with an
unusually strong E** (holdout scenarios + twins) — it is a *dark* factory, not a *learning* one, as
publicly described; (b) this project is at **L2 with a strong E and a rich, retained signal** —
which is exactly the position from which L3 is a bounded engineering step, not a research leap.

## 9. Research questions

The questions below are phrased so each has a measurable answer on this repository's data, and so
that a negative result is still a result.

- **RQ1 (Attribution).** Do retained lessons change outcomes? Given `EXP-*` records injected into
  a task's prompt, does the class of mistake they name recur less often than in tasks where they
  were absent? *Null hypothesis:* recurrence rate is independent of retrieval.
- **RQ2 (Re-run over report).** What fraction of defects that reached "done" in an implementer's
  report were caught only by the reviewer re-executing claims, versus by reading the report? *This
  project's record so far: all serious ones by re-running, none by reading — but n is small and
  uncontrolled.*
- **RQ3 (Evaluator strength vs throughput).** How does the cost of E (gate time, ceremony,
  re-proposals) trade against defects escaping to the next task? Where is the knee?
- **RQ4 (Holdout effect).** When claims are graded by scenarios the implementer cannot see, does the
  implementer's report-vs-reality gap shrink? (StrongDM's central bet, untested in the open.)
- **RQ5 (Safe automation of L_M/L_Π).** Can a model write `EXP-*` records and prompt-template edits
  from traces such that, under regression validation, outcomes are no worse than the human-authored
  ones — and can attribution be computed automatically?
- **RQ6 (Evaluator drift under L_E).** When the harness's own rules are edited by a model, does the
  escape rate of a fixed, hidden defect set increase? (The reward-hacking question, measured.)

## 10. Metrics and the data that already exists

### 10.1 Metrics (all computable from the ledger + transcripts)

| Metric | Definition | Source |
|---|---|---|
| **Escape rate** | defects found after a task's gates passed ÷ defects found in the task | later tasks' `EXP-*` `example_fix` shas and ledger review notes |
| **Re-run catch rate** | defects caught by reviewer re-execution ÷ all defects caught in review | group review notes in `TASK-*.yaml` (every group records how it was caught) |
| **Report gap** | claims in an implementer's report contradicted by re-execution ÷ claims | transcripts (reports) vs review notes |
| **Recurrence** | for each `EXP-*`, occurrences of its mistake class in later tasks | transcripts, classified against `correct_rule` |
| **Prevention** | `times_prevented` — a retrieved record whose class did not recur where it plausibly would have | needs the attribution step (§7.3) |
| **Proof integrity** | proofs refused by the classifier as weakened ÷ proofs amended | `risk verify` output |
| **Ceremony cost** | wall-clock in endgame (reconcile → gates) ÷ wall-clock in implementation | transcript timestamps |
| **Gate re-stale cost** | full re-gates triggered by non-attestation commits | git log × attestation allowlist |
| **Crossed-order rate** | implementer replies of the form "already done / crossed in flight" ÷ orders sent | transcripts |
| **Environment-race incidents** | failures whose root cause was shared state (DB, clock, tree) | `EXP-0012`, `EXP-0013`, `EXP-0016`, `EXP-0021`, review notes |
| **Subtask review rejection rate** | subtasks an independent reviewer rejected ÷ implementation subtasks | `TASK-NNNN.subtasks.yaml` + `harness(TASK-*): failed review` commits |
| **Agent stall time** | wall-clock between an agent's last commit and orchestrator intervention | worktree HEAD timestamps vs ledger commits (the control plane computes this now) |

**Measured in the TASK-0013/0014 session (2026-08-29), from the ledger:**

| Measure | Value | Source |
|---|---|---|
| Tasks completed concurrently | 2 (TASK-0013, TASK-0014) | task records, merges `f27f7dc` / `44be292` |
| Subtasks | 12 (6 each), 10 implementation + 2 orchestrator endgames | `TASK-00{13,14}.subtasks.yaml` |
| Independent subtask reviews | one per implementation subtask, Opus, outside the implementer | subtask sidecars, `harness(TASK-*.N)` commits |
| Defects caught **pre-merge** by those reviews | 5 recorded rejections — octal-literal DNS bypass (`6a9e73a`), chunked-body cap + uncovered `urllib.request` (`e1d1f72`), relay path traversal (`e1f6dd6`), five canonicaliser defects (`c59525c`), RSC render-prop 500 (`8364d53`) | rejection commits + `EXP-0015`/`0018`/`0019` |
| Blocking risk claims proven | 21 (TASK-0013, at `891bd29`) + 27 (TASK-0014, at `98aa6fe`), zero unproven | `risk verify` records |
| Commits | 213 (`db1a249..3b9e9a5`) | `git log --oneline db1a249..HEAD \| wc -l` |
| Re-gate cost | **27 gate commits**, two full passes over 13 tasks, 16:08–19:00 local ≈ 5–6 min per gated task | `harness(gates)` commit timestamps |
| Avoidable share of that cost | ~half — pass 2 existed only because `INV-QA-0002` was restamped *after* pass 1 gated everything | `743333c` vs the pass-1 timestamps |
| Gate flake rate | **4 first-attempt failures across 27 gate runs (15%), all green on retry** — TASK-0004, 0008, 0012, 0014. Node ids are live-stack shared-state races (`test_blob_reconciler.py` ×2, `test_fixture_disposal_concurrency.py`), not product defects. Cited from **local evidence, not the ledger**: `.harness/evidence/regate-2026-08-30/gate-TASK-*.try1-FAILED.txt` (gitignored batch-driver logs); queued as `LIM-live-stack-test-races`. **The ledger itself records none of this** — no gate record or commit body in `db1a249..HEAD` mentions a retry, and the only re-run visible in git is TASK-0004's duplicate pass-1 gate. That gap is the finding: **absorbed retries must be written to the ledger, or the flake rate is unmeasurable from the artefact that is supposed to be the audit trail.** | `.harness/evidence/regate-2026-08-30/`, `harness(gates)` commits, `TASK-*.yaml` gate blocks |
| New learned records | 7 `EXP` (0015–0021), 1 `INV` (`INV-NET-0001`), 1 `LIM` | `.harness/learned/`, `sanctioned-exceptions.yaml` |

### 10.2 The dataset this project has already produced

- 8 substantive sessions (~60 MB JSONL; rendered to Markdown under `docs/transcripts/`), with
  every implementer report and every reviewer re-run in sequence.
- A git ledger of 14 tasks (13 with records) with per-group review notes, ~100 risk claims with
  proof node ids and verify results, 13 gate records × multiple re-gates, 21 `EXP` and 19 `INV`
  records with provenance — plus, from 2026-08-29, **12 subtask records** carrying an assigned
  model, owned paths, proofs and review outcome, which is the first data in this project that
  supports a *per-subtask* difficulty-vs-model analysis (Opus on the address policy, fetcher and
  contracts amendment; Sonnet on the canonicaliser, React work and robots/sitemap layer).
- ~70 automated security-review sessions (a natural experiment in a *second*, independent evaluator).
- Two documented false-alarm classes on the reviewer's own method (PYTHONPATH, dirty tree) — useful
  as labelled noise.

That is enough to compute every metric in §10.1 *retrospectively*, which is the first paper's
empirical core: a longitudinal case study, not a benchmark.

## 11. Experimental protocol

### 11.1 Retrospective study (no new runs needed)
1. Label every defect in the ledger and transcripts with: task, group, how caught (report / re-run
   / gate / invariant / later task / owner), root-cause class, whether an `EXP` for that class
   existed *and was retrieved* at the time.
2. Compute escape rate, re-run catch rate, report gap, recurrence, ceremony cost per task
   (TASK-0004 → TASK-0012).
3. Test RQ1 with a simple contingency: recurrence of class *c* in tasks where `EXP(c)` was retrieved
   vs not. With n≈13 classes the result is descriptive, not significant — say so.

### 11.2 Prospective A/B on the next tasks (TASK-0013 → 0016)
Hold S, E and the model fixed. Vary one thing per task pair:
- **Holdout scenarios on/off** (RQ4): TASK-0013 with the scenario suite hidden from the implementer;
  TASK-0016 with the current visible-claims regime. Measure report gap and escape rate.
- **Machine-written vs human-written EXP records** (RQ5): after each group, a bounded agent mines
  the transcript and proposes `EXP` candidates; a human accepts/rejects; both sets are retrieved
  into the next group; recurrence is measured per author.
- **Ceremony ablation** (RQ3): make `docs/**` attestation-exempt for one task and measure
  re-gate count and any escape.

### 11.3 Ablations on the evaluator (RQ2, RQ6) — replay, not live
Using retained commits, replay group reviews with components of E disabled — no RED-at-parent
proof, no amendment classifier, no `require_narrow`, no invariants — and count which historical
defects each ablated E would have accepted. This is cheap (git + pytest) and gives the paper its
"what each rule is worth" table.

### 11.4 The L3 prototype (the engineering contribution)
Build the smallest closed loop and measure it:
- **Miner**: renders τ_t, clusters failures into verifier-grounded patterns (the transcript
  converter and the five reader-agent briefs used to write this document are the prototype).
- **Proposer**: emits `EXP-*` candidates *and* dispatch-brief edits, each with a **prediction**
  ("the next task will show zero instances of class *c*").
- **Validator**: `verify_experience.py` (retrievable), `check.py` (well-formed, proof live), and a
  regression replay on the last two tasks' endgames.
- **Attributor**: after the next task, checks each prediction against τ_{t+1} and writes
  `times_prevented` / `times_failed` by machine.
- **Governance**: proposer may write only under `.harness/learned/` and the prompt templates;
  `tools/harness/`, `tests/invariants/`, the scenario suite and the schemas are read-only to it.

## 12. Instrumentation to add now (so the data exists later)

Cheap changes that turn future tasks into clean data — each a small harness fix, none changing E's
verdicts:
1. **Structured review notes.** Replace the free-text group comments in `TASK-*.yaml` with a
   `review:` list: `{group, defect, caught_by: report|rerun|gate|invariant|later, class, exp}`.
2. **Retrieval log.** `retrieve.py` writes which records were injected into which task/group
   (`.harness/retrieval-log.yaml`) — the independent variable for RQ1.
3. **Report capture.** Each implementer's final report saved verbatim next to its group
   (`.harness/reports/TASK-NNNN-<group>.md`) — the report-gap denominator.
4. **Prediction field on EXP.** `predicts:` — a falsifiable sentence and a matcher (a regex over
   future review notes or a test node id) — the hook the attributor needs.
5. **Timing.** `gate.py` and the endgame script already stamp `ran_at`; add `started_at` so
   ceremony cost is computable without transcripts.
6. **Security-review binding.** Non-empty findings open a ledger item; a session with no verdict
   is a finding — turning ~70 silent runs into a measurable second evaluator.

## 13. Related work — where this sits

- **Reflection and episodic memory in agents** — Reflexion (Shinn et al., 2023) stores verbal
  self-critique for the next attempt; Voyager (Wang et al., 2023) grows a skill library; ExpeL (Zhao
  et al., 2023) distils experiences into rules; Agent Workflow Memory (Wang et al., 2024) induces
  reusable workflows. All operate inside one benchmark loop with the *task* as the unit; this project's
  unit is a multi-day engineering task with a provenance ledger, and its memory carries
  *applicability* (`preconditions`, `expires_when`) — a field the above lack.
- **Harness self-improvement** — Self-Harness (Zhang et al., 2026): weakness mining → bounded
  proposal → regression validation on a fixed evaluator; Darwin Gödel Machine and AlphaEvolve
  (2025): evolutionary search over harness/programs with an external fitness. This document adopts
  their evaluator-outside-the-loop discipline and adds the *attribution* step and the governance tuple.
- **Spec- and scenario-driven factories** — StrongDM Attractor (2026): NLSpec + holdout scenarios +
  digital twins, no human review. This project contributes the *provenance ledger* such a factory
  lacks in public descriptions, and treats the holdout as an evaluator design choice to be measured
  (RQ4) rather than assumed.
- **Specification gaming** — Palisade (2025) and the "specification overfitting" survey (Roth et al.)
  motivate the anti-`assert true` mechanisms: RED-at-parent proofs, the amendment classifier,
  narrowness rules.
- **Harness disclosure and benchmarking** — Claw-SWE-Bench and *Stop Comparing LLM Agents Without
  Disclosing the Harness* (2026): the harness is a controlled variable. This document's tuple
  ⟨S, Π, E, M, G⟩ is a candidate disclosure format.

## 14. Threats to validity (state them before a reviewer does)

- **Single project, single owner, single model family.** Everything here is one longitudinal case;
  effect sizes are illustrative until replicated on a second repository.
- **The orchestrator wrote the ledger it is measured by.** Review notes, risk claims and `EXP`
  records were authored by the same model whose behaviour they evaluate. The retrospective labels
  in §11.1 must be produced by an independent reader (a different model, or a human), blind to the
  original notes.
- **Model drift.** Sessions span model versions; a "learning effect" may be a model effect. Record
  model ids per session (they are in the transcripts) and stratify.
- **Hawthorne/instruction effects.** Injected `EXP` records also change the *prompt*; separating
  "memory helped" from "a longer prompt helped" needs a length-matched control.
- **Noise in the evaluator itself.** Two documented false-alarm classes on the reviewer's method;
  environment races produced "flakes" that were not code. Treat E's verdicts as data with error bars.
- **Survivorship in the transcripts.** Sidechain (subagent) transcripts are separate files; some
  early sessions were compacted. State what was and was not read.

## 15. Publication roadmap

1. **Now — technical report / blog** (this document + the learning document): the taxonomy
   (§8), the tuple (§7), the retrospective metrics (§11.1) with honest n, the ablation table
   (§11.3). Venue: arXiv cs.SE + a practitioner post. Claim: *a provenance-ledger harness that makes
   "done" mechanical, and a measured account of what each rule caught.*
2. **After TASK-0013–0016 — workshop paper**: the prospective A/B (§11.2) with the L3 prototype
   (§11.4) and machine attribution. Venues: agentic-SE or LLM-agents workshops at ICSE/FSE/NeurIPS.
   Claim: *self-learning at the memory/policy layer is safe under a fixed evaluator and measurably
   reduces recurrence — or it does not, and here is why.*
3. **After a second repository — conference paper**: replication on a different codebase and
   model, the evaluator-drift experiment (RQ6), and the holdout comparison (RQ4). Claim: *a
   governance tuple and attribution protocol under which harness self-improvement stays honest.*
4. **Artefacts** to release with each step: the ledger schema, the discovery/invariant pattern, the
   transcript-to-metrics pipeline, and the labelled defect dataset — the reusable parts.

## 16. Sources

- StrongDM, *The StrongDM Software Factory: Building Software with AI* (Feb 2026) — https://www.strongdm.com/blog/the-strongdm-software-factory-building-software-with-ai ; manifesto at https://factory.strongdm.ai/
- Simon Willison, *How StrongDM's AI team build serious software without even looking at the code* (7 Feb 2026) — https://simonwillison.net/2026/Feb/7/software-factory/
- Edmund Haselwanter, *Dark Factory Architecture: How Level 4 Actually Works* (22 Feb 2026) — https://www.infralovers.com/blog/2026-02-22-architektur-patterns-dark-factory/
- Stanford Law CodeX, *Built by Agents, Tested by Agents, Trusted by Whom?* (8 Feb 2026) — https://law.stanford.edu/2026/02/08/built-by-agents-tested-by-agents-trusted-by-whom/
- Dan Shapiro, *The five levels: from spicy autocomplete to the software factory* (Jan 2026) — https://www.danshapiro.com/blog/2026/01/the-five-levels-from-spicy-autocomplete-to-the-software-factory/
- Lilian Weng, *Harness Engineering for Self-Improvement* (4 Jul 2026) — https://lilianweng.github.io/posts/2026-07-04-harness/
- Ben Dickson, *A primer on self-improving agent harnesses* (15 Jul 2026) — https://bdtechtalks.substack.com/p/a-primer-on-self-improving-agent
- Zhang et al., *Self-Harness* (2026) — https://arxiv.org/abs/2606.09498 ; Darwin Gödel Machine, AlphaEvolve and GEPA as summarised by Weng
- *Claw-SWE-Bench* and *Stop Comparing LLM Agents Without Disclosing the Harness* (2026) — https://arxiv.org/pdf/2606.12344 , https://arxiv.org/pdf/2605.23950
- SWE-agent ACI numbers as summarised in *Best Agent Harnesses 2026* — https://futureagi.com/blog/best-agent-harness/
- Shinn et al., *Reflexion: Language Agents with Verbal Reinforcement Learning* (2023) — https://arxiv.org/abs/2303.11366
- Wang et al., *Voyager: An Open-Ended Embodied Agent with Large Language Models* (2023) — https://arxiv.org/abs/2305.16291
- Zhao et al., *ExpeL: LLM Agents Are Experiential Learners* (2023) — https://arxiv.org/abs/2308.10144
- Wang et al., *Agent Workflow Memory* (2024) — https://arxiv.org/abs/2409.07429
- Zhang et al., *Darwin Gödel Machine* (2025) — https://arxiv.org/abs/2505.22954 ; Novikov et al., *AlphaEvolve* (2025) — https://arxiv.org/abs/2506.13131 ; Agrawal et al., *GEPA* (2025) — https://arxiv.org/abs/2507.19457
- Palisade Research on specification gaming in reasoning models (2025) and Roth et al., *Specification Overfitting* survey, as cited by the Infralovers analysis above
- This repository: `docs/learning/how-this-project-was-built.md`, `docs/harness-design.md`, `docs/harness-fix-plan.md`, `.harness/learned/`, `docs/transcripts/`
