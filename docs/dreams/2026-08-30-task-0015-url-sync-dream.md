# Dream — 2026-08-30, TASK-0015 URL snapshot model and synchronisation

Session: Fable orchestrating eight subtasks (.1–.8, Opus for contracts/persistence/crawl/
sync/embeddings/isolation, Sonnet for provenance and the headed browser proof) plus a
Fable endgame, on branch `phase-2`, from proposal to `complete` merged at `b7044de` (gates
pass at `9c4373f`, agentic pass `697a13a`, not pushed). Companion records: `EXP-0022..0026`,
contracts §15 + §14.12, ADR 0042, migration `0011_knowledge_pages`, `.harness/tasks/
TASK-0015.yaml` and `.subtasks.yaml`, briefs `.harness/briefs/TASK-0015.*`.

## Outcome

- A URL `SourceVersion` is a snapshot, not a body: stable page identity separated from
  immutable page content, membership over page versions, differential reuse by
  `content_sha256` with chunks copied by reference and nothing re-embedded, tombstoning as
  membership absence atomic with the existing activation CAS.
- Per-page failure does not fail the snapshot; 1h/4h/24h backoff lives in one write path; a
  due set never re-syncs unchanged pages; page provenance (URL + fetch date) surfaces in the
  retrieval preview; an admin can trigger sync for every URL source of an agent from one
  request.
- DEC-04 resolved: the `openai_compatible` embedding adapter, landed under the single
  §14.12 egress exemption, with the API key as a two-channel secret (`SecretStr` closes the
  `ValidationError`-envelope leak and the format-string leak independently — one mechanism
  does not cover both).
- `source_sync` becomes a supported worker job kind; `agent_sync` names a request, not a
  job — the route fans out directly to per-source `source_sync` rows and no `agent_sync`
  row is ever persisted, so the worker's closed job-kind set stays untouched by it.
- Verification: 2015 pytest passed / 1 skipped, mypy clean (118 files), `risk verify` 47
  blocking claims passing with the hard-errors section empty, 13 accepted-risk rows carry
  owner/date/reason with original node ids intact.

## Lessons (imperative)

- Never treat a green `risk verify` as durable if the task record's `commits` list was
  still empty when it ran. The mutation-surface check reads `commits` to decide which proof
  files were touched in-task; with `commits: []` it has nothing to iterate and is silently
  inert, not passing. Filling `commits`/`retrieval`/`agent` after the fact re-arms the check
  and can flip a recorded PASS to 35 hard errors that were latent the whole session — this
  is exactly what happened here (`EXP-0026`), and only an independent review caught the gate
  recorded over a verifier nobody had re-run. Fill the ledger's data-bearing blocks *before*
  the verify you intend to trust, not after.
- A recorded root cause for an intermittent failure is a hypothesis until it is measured,
  even when a limitation entry states it with confidence and a fix is already scoped against
  it (`EXP-0025`). `LIM-live-stack-test-races` blamed infra tests racing the live
  reconciler/worker containers over shared rows; the actual logs in
  `.harness/evidence/regate-2026-08-30/` showed one shape, not three — a Postgres SSL-upgrade
  refusal raised inside the failing test's own traceback in every case, no row ever released
  by a live container. Forcing genuine saturation (250 concurrent connects) produced a
  *different* error entirely, closing the door on the original theory. The orchestrator
  dropped the scoped architectural fix (a second database for infra tests) and the
  deliverable named for it on that evidence, mid-task, by ruling — cheaper than building the
  wrong fix well.
- A rebuilt production image can fail to boot even when pytest, mypy and every invariant
  pass, because every check in this repo runs with the `dev` extra installed (`EXP-0023`).
  `httpx` sat on the application entry point's import path (`config.py` → embedding-provider
  selection → `api/main.py`) while declared only in `dev`; `pydantic` and `starlette` wore
  the same defect, working only because fastapi happened to pull them. A module imported at
  module scope by anything on `api/main.py`'s import path belongs in the base dependency
  set, not `dev`, regardless of where it's exercised.
- In a shared worktree the working tree is not one subtask's private space — `git add -A`
  (or any bulk add) stages whatever is sitting there, including another subtask's
  uncommitted work (`EXP-0024`). Subtask `.7`'s GREEN commit absorbed eleven files that
  belonged to `.6` (an egress invariant and its tests) into a commit whose subject, sidecar
  row and ledger entry all say `.7`. The code was correct; the provenance was wrong, and a
  later reader asking "when did this invariant land, under which review?" gets the wrong
  answer. Stage by explicit path in a shared worktree, never by wildcard, whenever a second
  subtask has work in flight.
- Parallel-agent interface gaps get negotiated through the orchestrator, not guessed at
  independently by each side. `.8`'s brief spelled out single-owner files ahead of time
  (`config.py` and `.env.example` to `.6`; `api/repository.py` and the fake repo to `.2`; the
  worker/pipeline files to `.3`, not `.4`) precisely because two subtasks editing the same
  shared file from two locally-correct-but-stale views is a recorded failure mode
  (`EXP-0004`), and a Protocol method that never lands in the fake breaks the offline suite
  repo-wide, not just one subtask's tests.
- `DEC-04`, `DEC-05`-style open decisions belong resolved in `.1`'s contracts amendment
  before any code commit — `TASK-0015.risk.yaml`'s `property_framing` is only an oracle if
  `authored_at <= implementation_started_at`. `.1` landing alone, first, is what let `.2`,
  `.6`, `.7` run concurrently afterward with genuinely disjoint owned paths.
- The retrieval-preview panel never renders `page:` provenance even though `.5` serializes
  it — a UI gap discovered at `.8`, carried forward explicitly rather than silently dropped:
  it is now the first named deliverable of TASK-0016.4.
- Deviate from a written close-plan step only on an explicit, dated ruling, and record the
  deviation where the plan lives. The plan's step `.9` called for an intermediate re-gate
  between TASK-0015 and TASK-0016; the owner's one-session instruction made an intermediate
  re-gate self-defeating (it would re-stale immediately), so the advisor-recommended
  deviation — one batch re-gate of all 16 tasks at final HEAD after 0016 merges — was written
  into `.harness/kickoff.yaml` and `docs/phase2-close-plan.md` §0 rather than just done.

## What the harness proved vs. what stayed on trust

- Proved: the snapshot/membership/tombstone model end to end against a real Postgres
  (migration `0011`, repository methods, fake repo kept in lockstep), the CAS-atomic
  activation path, the secret's two escape routes closed, the AST-verbatim re-proposal of
  12 tests carried over from an earlier verdict, mypy and the full offline suite with the
  stack up.
- Stayed on trust: no live crawl ran in e2e — `.8`'s headed browser proof exercises the sync
  UI and provenance display against seeded snapshots, not a real fetch against a real site.
  The crawl/backoff/due-set logic is proved by `.3`'s unit and integration tests against the
  worker, not by watching a real page actually get re-fetched on schedule in the browser.

## Residuals for the next session

- 80 findings from the stale-gate sweep recorded at `921e69c` are still open — the batch
  re-gate deferred to after TASK-0016 will need to clear or re-file every one of them, not
  just TASK-0015/0016's own.
- The retrieval-preview `page:` gap is TASK-0016.4's first job, not a nice-to-have.
- A port-parity flake and the parked accepted-risk rows' doubles on a mutation surface are
  both still open against the final re-gate; neither blocked TASK-0015 completion but both
  are named risks for it.
- Push to GitHub is still an owner decision, unmade.
- TASK-0016 is staged, not started: worktree `../wt/TASK-0016` exists with `.env`/npm
  installed, briefs and sidecar are installed, kickoff/factory point at 0016. Next session
  starts at `.1` (Opus), per `docs/phase2-close-plan.md` §0's verbatim trigger.
