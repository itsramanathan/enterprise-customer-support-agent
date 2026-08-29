# Phase 2 frozen contracts — TASK-0004 (Knowledge slice 1)

Frozen 2026-08-27 from `docs/phase2-plan.md` §2 before implementation starts,
mirroring `docs/specs/phase1-contracts.md`. Same framing rule as that document:
**a change to anything below is a decision recorded as a dated amendment, not an
edit.** The frontend and e2e slices may code against this before the backend
exists. Everything in `phase1-contracts.md` (session, tenancy, audit, error
envelope) still binds; this document only adds.

Scope reminder: text and Q&A sources only. Files, URL crawl, the nightly
scheduler, reranking/authority/freshness, real embedding providers are
deferred (plan §2 table) and nothing below reserves shapes for them beyond the
`source_type` enum being closed, not open.

---

## 0. The hole this slice closes

An agent today knows only its config. There is no way to give it knowledge,
no versioned record of what it was given, and nothing that proves a retrieval
answers from the current, sanitized, workspace-scoped corpus and nothing else.

**Decision: ingestion is a versioned, sanitize-first, atomically-activated
pipeline.** A source is an append-only history of immutable versions; only one
version is active; the active pointer flips in one transaction after every
chunk of the new version is committed; retrieval reads the active version and
nothing else; PII scrubbing runs before any persistence.

## 1. Domain model

    KnowledgeSource
      id uuid, workspace_id uuid, agent_id uuid,
      source_type 'text' | 'qa'         -- closed enum for this slice; any other value is 422
      title text (1..200 chars, non-blank),
      active_version_id uuid null,      -- the ONE pointer retrieval reads (§4)
      disabled_at timestamptz null,     -- tombstone; never a hard delete
      created_at, updated_at

    SourceVersion                        -- immutable once written
      id uuid, source_id uuid, version int (1-based, unique per source),
      content_sha256 text,               -- server-computed over the SANITIZED content
      content text,                      -- sanitized; raw content is never stored
      qa jsonb null,                     -- for source_type='qa': [{question, answer}], sanitized
      status 'staged' | 'active' | 'superseded' | 'failed',
      created_by uuid, created_at

    IngestionJob
      id uuid, source_id uuid, source_version_id uuid,
      status 'queued' | 'running' | 'succeeded' | 'failed',
      error text null,                   -- user-visible; never a stack trace
      started_at, finished_at, created_at

    KnowledgeChunk
      id uuid, workspace_id uuid, agent_id uuid, source_id uuid, source_version_id uuid,
      ordinal int, text text (sanitized), embedding vector(EMBEDDING_DIMENSIONS),
      created_at

Rules:
- **Edit = new version.** `PUT` on a source appends `SourceVersion` N+1; no
  existing version row is ever updated (DB trigger, same shape as migration
  0005's published-config guard). Identical sanitized content (same
  `content_sha256` as the current active version) is accepted and still creates
  a version — ADR 0003's differential rule applies at *ingestion* (a train on an
  unchanged hash may short-circuit to `succeeded` without re-embedding), not at
  the write.
- **Sanitize before persist.** The PII scrubber (`adapters/knowledge/sanitizer.py`)
  runs on request content before the version row is written; chunks and
  embeddings are derived from the sanitized version text. There is no code path
  that persists raw request content. `content_sha256` is over sanitized text so
  the hash can never leak a raw value either. The scrubber's pattern set lives
  in one module and is the single seam the PII-boundary tests exercise.
- **Q&A shape.** `source_type='qa'` carries `qa: [{question, answer}]` (1..500
  pairs, each field 1..4000 chars); `content` for a Q&A version is the
  canonical rendering `Q: …\nA: …` used for chunking, generated server-side.
  `source_type='text'` carries `content` (1..`KNOWLEDGE_MAX_CONTENT_CHARS`
  chars, env, default 200_000) and `qa` must be absent.
- **Tombstone, not delete.** `DELETE` sets `disabled_at`. A disabled source:
  rejects edit and train with `409 conflict`; its chunks are excluded from
  retrieval immediately (query filters `disabled_at IS NULL`, not a chunk
  purge); stays listed with `status: disabled`. Re-enable is out of scope for
  this slice (no route) — recorded so it is not mistaken for an oversight.

## 2. Ingestion pipeline and activation (ADR 0003 rules 2–4, ADR 0004)

`POST .../train` creates an `IngestionJob` for the source's **latest** version
and runs it through the injectable `IngestionRunner` port. Slice 1 binds an
**inline runner** (executes synchronously inside the request after the job row
is committed as `queued`, returns 202 with the job) — no worker, queue, or
Redis. Because the runner is a port, the API shape (202 + poll) is already the
async shape; slice 2+ swaps the adapter, not the contract.

Stages, in order, each failure marking the job `failed` with a visible `error`
and leaving `active_version_id` untouched:

    parse → (already sanitized at write) → chunk (ChunkingStrategy port, fixed-window
    baseline: KNOWLEDGE_CHUNK_WINDOW_CHARS default 800, overlap 100)
    → embed (EmbeddingProvider port) → stage chunks (status stays 'staged')
    → ACTIVATE

**Activation is one transaction with a compare-and-set:**

    UPDATE knowledge_sources
       SET active_version_id = :new_version
     WHERE id = :source_id AND workspace_id = :ws
       AND disabled_at IS NULL
       AND active_version_id IS NOT DISTINCT FROM :expected_previous   -- the version the job started from
    -- 0 rows → job fails 'activation lost' (train||train loser, or train||disable)
    -- 1 row  → in the same txn: previous version status='superseded', new version 'active',
    --          job 'succeeded', audit event 'knowledge.train'

Consequences the tests pin:
- staged chunks are never retrievable (§4 joins on `active_version_id`);
- a crash anywhere before the flip leaves the previous version serving;
- two concurrent trains on one source yield exactly one `succeeded` and one
  `failed` — never two actives, never a half-flip;
- a tombstone racing a job wins (the `disabled_at IS NULL` predicate is
  re-checked under the activation transaction, not at enqueue);
- a job for a version that is no longer the latest (edit || train) still
  activates *its own* version if the CAS holds — the edit does not retarget the
  running job; the newer version is simply not active until its own train.

Job status is read via `GET .../knowledge/jobs/{job_id}`; it is per-request
state from the row, never from process memory (prerequisite in plan §4).

### 2.1 Amendment (2026-08-28, TASK-0008 / P2-037): `IngestionJob.error` content policy

**Decision, not an edit.** The field's shape is unchanged (nullable string).
Its content is now a sentence from a closed translation table
(`adapters/knowledge/errors.py`: simulated failure, provider unavailable,
content unprocessable, activation lost, internal) followed by
`Support code: <request_id>`. Raw exception text, exception class names,
environment-variable names, DSNs and tracebacks never reach the field; the
full diagnostic is logged server-side with the same `request_id` rendered in
the line (`api/logging_config.py`). Enforced by
`tests/invariants/test_job_errors_are_translated.py` over every
`mark_job_failed` call site.

## 3. Embedding provider — DEC-04 open, no model IDs in source

`EmbeddingProvider` is selected by `KNOWLEDGE_EMBEDDING_PROVIDER` (env, via
`api/config.py`). Slice 1 ships exactly one adapter, `deterministic`: a
content-hash-seeded, dimension-fixed vector (`EMBEDDING_DIMENSIONS`, default
64) that is offline, reproducible, and good enough to prove provenance,
scoping, and activation — **not** semantic quality. Retrieval-quality claims
are explicitly not made in this slice. Unset provider → the process refuses to
start, same fail-closed shape as `SESSION_SECRET`/`DEFAULT_AGENT_MODEL_ID`. A
real provider is a new adapter plus a model id resolved through config; the
name of any model never appears in Python or TypeScript.

### 3.1 Amendment (2026-08-28): provider default

**Decision, not an edit.** `KNOWLEDGE_EMBEDDING_PROVIDER` defaults to
`deterministic` rather than refusing when unset. The fail-closed rule above
exists to stop a *guessed model* reaching production; the deterministic
provider is not a model, it is the offline baseline the plan (§10) calls a
"reversible local default", and it is the only value that exists in this
slice. `select_embedding_provider` still refuses any value that is not a
registered provider (including an explicit empty string), which is the
property that matters. When a real provider adapter lands, the default
stays `deterministic` and production deployments must set the variable
explicitly — that is the point at which "unset in production → refuse"
should be added (same shape as the seeded identity provider's production
refusal), and this amendment is the record that it was deferred, not
forgotten.

## 4. Retrieval preview (read-only)

    POST .../knowledge/retrieval-preview  {query, limit?}  -> {chunks:[{chunk_id, text, score,
                                                                source:{id, title, source_type,
                                                                version_id, version}}]}

- The query is bound to `workspace_id` **and** `agent_id` and joins
  `knowledge_chunks.source_version_id = knowledge_sources.active_version_id`
  with `disabled_at IS NULL`. Isolation is in the query shape; there is no
  post-filter step that could be forgotten.
- Order: cosine distance ascending under the active provider (raw similarity;
  no reranking, freshness, or authority — Phase 3, plan §2).
- `limit` 1..`KNOWLEDGE_PREVIEW_MAX_LIMIT` (default 20), default 10; out of
  range → 422 (reject, never clamp — same rule as the agents-list amendment).
- Side-effect free: no rows written, no audit event.
- Empty `query` / whitespace → 422.

## 5. Tenancy and roles

The risk YAML's `builder` is **`editor`** in Phase 1's `viewer < editor < admin
< owner` hierarchy; there is no new role.

| Action | viewer | editor | admin | owner |
|---|---|---|---|---|
| list sources, read a source, read job status, retrieval preview | yes | yes | yes | yes |
| create / edit / disable a source | no | yes | yes | yes |
| train | no | yes | yes | yes |

Why train stays at editor although it changes what retrieval returns: no
runtime consumes retrieval in this slice — the preview is a builder tool, so
activation has no production impact yet. **Amendment trigger, recorded now:**
when a conversation runtime reads `active_version_id`, train on an agent with a
published config escalates to admin under Phase 1 §3's "roles gate by
production impact" rule, implemented the same way (escalate inside the route
after loading the agent).

Non-member → 404 identical to a nonexistent agent, on every verb including
preview; too-low role → 403. Unchanged from Phase 1.

## 6. API surface (frozen)

All under `/api/v1/workspaces/{ws}/agents/{aid}`; all require a session; all
use the existing error envelope `{code, message, request_id}`.

    GET    /knowledge/sources                       -> {sources:[Source]}                       (see 6.1 for paging)
    POST   /knowledge/sources   {source_type, title, content? | qa?, reason?}
                                                    -> {source: Source}                          201
    GET    /knowledge/sources/{sid}                 -> {source: Source, versions:[Version]}
    PUT    /knowledge/sources/{sid}  {title?, content? | qa?, reason?}
                                                    -> {source: Source}      (new version if content/qa present)
    DELETE /knowledge/sources/{sid}  {reason?}      -> {source: Source}      (tombstone; 409 if already disabled)
    POST   /knowledge/sources/{sid}/train {reason?} -> {job: Job}                                202
    GET    /knowledge/jobs/{job_id}                 -> {job: Job}
    POST   /knowledge/retrieval-preview {query, limit?} -> {chunks:[…]}      (§4)

    Source = {id, agent_id, source_type, title, status: 'empty'|'staged'|'active'|'failed'|'disabled',
              active_version: {id, version, content_sha256, created_at} | null,
              latest_version: {id, version, content_sha256, status, created_at} | null,
              latest_job: {id, status, error, finished_at} | null,
              disabled_at, created_at, updated_at}
    Version = {id, version, content_sha256, status, created_at}   -- content is NOT echoed in lists;
                                                                  -- GET /sources/{sid} includes content of latest_version only
    Job     = {id, source_id, source_version_id, status, error, started_at, finished_at, created_at}

`Source.status` is derived, never stored: `disabled` if `disabled_at`;
`active` if `active_version_id`; else `failed` if latest job failed; else
`staged` if a version exists; else `empty`.

Errors: `validation_error` 422 (missing/blank content, bad `source_type`,
oversized content, `qa` on a text source, `query` blank, bad `limit`);
`conflict` 409 (edit/train/disable on a disabled source; train while a job for
the same source is `queued|running`); `not_found` 404 (agent/source/job not in
this workspace, and non-membership); `forbidden` 403; `unauthenticated` 401 —
including a **malformed `user_id` in the cookie** (fail-closed 401, never 500;
prerequisite from plan §4).

Audit actions (one event per mutation, same transaction, `resource_type`
`knowledge_source` | `ingestion_job`): `knowledge_source.create`,
`knowledge_source.update` (title-only edits included),
`knowledge_source.new_version`, `knowledge_source.disable`, `knowledge.train`
(written at activation with `before/after` = previous/new `active_version_id`),
`knowledge.train_failed`.

### 6.1 List paging

`GET /knowledge/sources` adopts the agents-list amendment verbatim
(phase1-contracts §6.1): no params → every row, no `total`; `limit` → bounded
window + `total`; `limit` 1..`MAX_PAGE_SIZE` else 422; `offset` requires
`limit`. Order `created_at, id`. Ingestion creates far more rows than agents
(plan addendum B), so this surface ships paginated from day one.

## 7. Migrations

`0001`–`0005` are applied and immutable (INV-DB-0001). New revisions only,
split by concern so two agents never edit one file (EXP-0004):

- `0006_knowledge_sources_versions_jobs` — `knowledge_sources`,
  `knowledge_source_versions` (+ immutability trigger on non-status columns;
  `status` transitions only staged→active→superseded, staged→failed),
  `ingestion_jobs`; FK `knowledge_sources.active_version_id →
  knowledge_source_versions.id`.
- `0007_knowledge_chunks_pgvector` — `knowledge_chunks` with
  `vector(EMBEDDING_DIMENSIONS)`, composite index
  `(workspace_id, agent_id, source_version_id)`, and an ivfflat/hnsw index on
  `embedding` (choice recorded in the migration docstring; `0001` already
  enables the extension).

`tests/invariants/` must discover these tables automatically (launch-prompt
rule: enumerate from the schema, assert discovery non-empty).

## 8. Ports (stated decision — existing port not mutated)

`ports/knowledge_engine.py` (`retrieve_candidates`/`select_context`/
`run_nightly_batch_sync`/`publish_conflict_event`) has no ingestion or CRUD
verbs. Slice 1 adds `ports/knowledge_ingestion.py`:

    class KnowledgeIngestion(Protocol):
        async def run(self, job_id: UUID) -> IngestionJob: ...     # inline adapter in slice 1
    class EmbeddingProvider(Protocol):
        dimensions: int
        async def embed(self, texts: list[str]) -> list[list[float]]: ...
    class ChunkingStrategy(Protocol):                              # ADR 0004, existing stub made real
        def chunk(self, text: str, options: ChunkingOptions) -> list[str]: ...

`retrieve_candidates` on the existing port gains a pgvector-backed adapter
(`adapters/knowledge/pgvector_knowledge_store.py`) that the preview route
calls; the port signature is unchanged. `KnowledgeChunk`'s `source: str`
field is too thin for provenance — the preview response builds provenance from
the store row, and widening the dataclass is an amendment for the slice that
first needs it in the port (Phase 3), not now.

ADR divergence recorded, ADRs not edited: ADR 0002 chose a managed RAG
platform; DEC-03 resolved the stack to Postgres+pgvector. A new ADR
(`ADR/0037-pgvector-reference-retrieval-store.md`) records pgvector as the
reference deployment with managed platforms as adapter options, and the
`KnowledgeIngestion` port addition.

## 9. Connection pool (prerequisite, rides in-slice)

All 15 `asyncpg.connect` call sites (`repository.py` ×13, `seed.py`,
`health.py`) move to a lifespan-managed `asyncpg.Pool` created in `main.py`
and injected into the repository. Multi-statement transactions (§1 write,
§2 activation) use `async with pool.acquire() as conn, conn.transaction():`.
Tests inject the pool via the existing settings resolver; no test opens its
own DSN. Health keeps its 2s timeout on `pool.acquire`.

## 10. Browser QA (INV-QA-0001)

Headed Playwright against the compose stack, journeys from plan §2's DoD:
train-and-preview, edit-then-preview-unchanged-until-retrain, failed-train-
leaves-previous-serving (transport-failure injection via the runner seam),
disable-removes-chunks (keyboard path on the confirmation), role-variant
journey (editor passes, viewer denied), cross-tenant not-found. The PII
boundary is API/DB-proven (`tests/api/test_knowledge_pii_boundary.py`,
`tests/invariants/test_knowledge_pii_persistence_boundary.py`) because the UI
cannot observe it.

## 11. Amendment (2026-08-28, TASK-0010): durable job execution

*Plan mapping: `docs/phase2-remaining-plan.md` rev 2 §1 assigns this
amendment the label "§8"; this file already had §8–§10 when it was frozen,
so the amendment takes the next free number. ADR 0038 records the decision.*

**Decision, not an edit.** §2's "slice 1 binds an inline runner" was a
binding, not a contract. From this amendment on, the job row in Postgres is
the unit of durability: the API and the CLI **only enqueue**; a separate
worker process **claims under a lease and executes**; every stage is
idempotent so a re-claim after a crash converges to the same end state. The
202 + poll contract (§2, §6) and the UI are unchanged.

### 11.1 `ingestion_jobs` columns (migration `0008_ingestion_jobs_durable`)

    kind                 TEXT NOT NULL DEFAULT 'train'
                         CHECK (kind IN ('train', 'source_sync', 'agent_sync'))
    requested_by         UUID NULL            -- users.id of the actor; the worker writes
                                              -- the audit event as this user
    request_id           TEXT NULL            -- correlation id of the enqueuing request;
                                              -- rendered as the job's Support code (§2.1)
    attempt              INT  NOT NULL DEFAULT 1 CHECK (attempt >= 1)
    max_attempts         INT  NOT NULL CHECK (max_attempts >= 1)   -- from Settings at enqueue
    lease_owner          TEXT NULL            -- worker identity; NULL when not claimed
    lease_expires_at     TIMESTAMPTZ NULL
    heartbeat_at         TIMESTAMPTZ NULL
    superseded_by        UUID NULL REFERENCES ingestion_jobs (id)
    failure_kind         TEXT NULL            -- closed set, adapters/knowledge/errors.py
    progress             JSONB NOT NULL DEFAULT '{}'::jsonb   -- crawl counters (TASK-0015)
    cancel_requested_at  TIMESTAMPTZ NULL     -- reserved; no route sets it in this task
    inject_failure       BOOLEAN NOT NULL DEFAULT false       -- §10's seam, now persisted

- `status` CHECK widens to `('queued','running','succeeded','failed','superseded')`.
  `superseded` is **terminal**; the frontend's terminal set gains exactly this
  value.
- `source_version_id` becomes **nullable** with `CHECK (kind <> 'train' OR
  source_version_id IS NOT NULL)`: a `source_sync`/`agent_sync` row is
  enqueued per *source* before any snapshot version exists (the sync produces
  it, TASK-0015); a `train` row still always names its version.
- `0008` ships a real `downgrade()` (drops the index and columns, restores the
  0006 CHECKs) — the review recipe for migration-dependent RED tests is
  `alembic downgrade 0007 → run RED → upgrade head`, and it dies without one.
- **In-task revision of `0008` (2026-08-28, after group (b) review)**:
  `queue TEXT NOT NULL DEFAULT 'default'`. A job belongs to exactly one
  queue; a worker claims only from its configured queue
  (`KNOWLEDGE_JOB_QUEUE`, §11.3); the API and `sync_due` enqueue into the
  configured queue. The one-open-job-per-source index stays
  **queue-agnostic** (a product invariant across queues). Motivation: a
  live worker consumed the infra suite's fixture jobs from the shared
  compose database — the standard multi-consumer job-table shape fixes
  that for any developer running `pytest` with the stack up, and TASK-0012
  (parse pool) / TASK-0015 (crawl) are the next legitimate consumers. `0008`
  had passed no gate and existed only on this task's compose database, so
  it is edited in place (downgrade → edit → upgrade; the immutability
  MANIFEST hash is bumped in the same commit) rather than minting `0009`,
  which the plan's ownership table already assigns to TASK-0011.
- **System actor for scheduler-enqueued rows.** `audit_events.actor_user_id`
  stays `NOT NULL` (INV-AUDIT-0001's meaning is kept). `seed.py` seeds one
  fixed-UUID **system user** (`DEFAULT_SEEDED_USERS` pattern, non-routable
  email, **zero memberships** — every workspace-scoped route 404s it, so it
  cannot act even with a forged session). `enqueue_due_source_syncs` takes a
  required `requested_by`; `sync_due` passes the seeded constant. The
  pipeline's refusal to run a row with `requested_by IS NULL` remains as the
  fail-closed guard and becomes unreachable by construction for scheduler
  rows; a claimed `source_sync` row is therefore failed with
  `unsupported_job_kind` and audited as the system actor, never left to
  burn `max_attempts` into `lease_expired`.
- Partial unique index `ux_ingestion_jobs_one_open_per_source ON
  ingestion_jobs (source_id) WHERE status IN ('queued','running')` — the
  one-open-job-per-source key that supersession and idempotent enqueue rely
  on.
- Existing rows are backfilled `kind='train', attempt=1, max_attempts=<the
  migration's documented constant, equal to the Settings default>`.
- `knowledge_sources` gains `next_sync_at TIMESTAMPTZ NULL` and
  `schedule_enabled BOOLEAN NOT NULL DEFAULT false`, read by `sync_due`
  (§11.4). Their write-side semantics (crawl config, backoff) are TASK-0015's
  amendment; in this task nothing writes them except tests.
- Failure kinds: the closed set in `adapters/knowledge/errors.py` gains
  `lease_expired` ("Training was interrupted and could not be completed after
  N attempts.") and `unsupported_job_kind` (a `source_sync`/`agent_sync` row
  claimed before TASK-0015 lands). `IngestionJob.error` content policy (§2.1)
  is unchanged: translated sentence + `Support code: <request_id>`.

### 11.2 Worker lease protocol

`python -m enterprise_support_agent.knowledge.ingestion_worker`, compose
service `worker` (same image as `app`, different command). Loop:

1. **Claim** — one statement:

       UPDATE ingestion_jobs j
          SET status = 'running', lease_owner = :me, lease_expires_at = now() + :lease,
              heartbeat_at = now(), started_at = COALESCE(started_at, now()),
              attempt = CASE WHEN j.status = 'running' THEN attempt + 1 ELSE attempt END
        WHERE j.id = (SELECT id FROM ingestion_jobs
                       WHERE status = 'queued'
                          OR (status = 'running' AND lease_expires_at < now())
                       ORDER BY created_at
                       FOR UPDATE SKIP LOCKED LIMIT 1)
        RETURNING <job columns>, <workspace_id, agent_id via knowledge_sources>

   (`RETURNING` cannot join; the real statement is `WITH claimed AS (UPDATE …
   RETURNING *) SELECT claimed.*, s.workspace_id, s.agent_id FROM claimed JOIN
   knowledge_sources s ON s.id = claimed.source_id`.) A row whose incremented
   `attempt` exceeds `max_attempts` is not run: the same worker marks it
   `failed` with `failure_kind='lease_expired'` and the translated error,
   pointer untouched. The inline host (§11.3) claims **by id** with the same
   guarded shape (`lease_owner = 'inline:<request_id>'`), so every post-claim
   write is guarded identically on both hosts.
2. **Heartbeat** — while the stages run, a companion task every
   `KNOWLEDGE_JOB_HEARTBEAT_SECONDS` sets `heartbeat_at = now(),
   lease_expires_at = now() + :lease WHERE id = :job AND lease_owner = :me
   AND status = 'running'`. Zero rows updated means the lease was lost: the
   worker abandons the job without writing anything further.
3. **Stages** — the shared pipeline module (`adapters/knowledge/
   ingestion_pipeline.py`): load job/source/version → hash short-circuit
   (`copy_chunks`, keyed) or chunk → embed → `stage_chunks` (**upsert** on
   `UNIQUE (source_version_id, ordinal)`; a re-run after a partial stage
   yields the identical chunk set) → `activate_version` (the existing CAS
   transaction, which also marks the job `succeeded` and writes
   `knowledge.train` as `requested_by` with `request_id`). The inline runner
   (§11.3) hosts the same module; there is exactly one stage implementation.
4. **Failure** — any stage exception marks the job `failed` with a
   translated `error` and `failure_kind`, exactly as §2.1; a persisted
   `inject_failure=true` raises the simulated failure inside the worker.

Every write in steps 2–4 is guarded by `lease_owner = :me AND status =
'running'`, so a worker that lost its lease can never overwrite a successor's
work. Recovery is only ever the claim predicate's second branch — nothing
else re-schedules.

### 11.3 Execution mode (`api/config.py`)

    KNOWLEDGE_JOB_EXECUTION        inline | worker   (default: inline; inline is REFUSED at
                                   Settings construction unless ENVIRONMENT is development|test —
                                   the knowledge_ingestion_failure_injection shape. Compose sets
                                   worker explicitly for app, worker and scheduler.)
    KNOWLEDGE_JOB_LEASE_SECONDS    positive; must exceed KNOWLEDGE_JOB_HEARTBEAT_SECONDS (default 60)
    KNOWLEDGE_JOB_HEARTBEAT_SECONDS positive (default 10)
    KNOWLEDGE_JOB_MAX_ATTEMPTS     positive; stamped on each job at enqueue (default 3)
    KNOWLEDGE_WORKER_POLL_SECONDS  positive number; idle sleep between empty claims (default 1 —
                                   in worker mode this is the UI's train latency floor, and the
                                   browser suite asserts `Job: succeeded` within 15 s)
    KNOWLEDGE_SYNC_DUE_AT          HH:MM UTC (default 02:00); the scheduler's firing time
    KNOWLEDGE_JOB_QUEUE            non-empty; the queue this process enqueues into / claims from
                                   (default "default"; infra tests use a per-test queue name)

Documented defaults live in `api/config.py`'s docstring and `.env.example`,
never as literals at a call site; `0008`'s `max_attempts` backfill constant
is pinned equal to the Settings default by a drift test (the
`EMBEDDING_DIMENSIONS` / `0007` precedent). `POST .../train` inserts the queued row
and, **only when the mode is `inline`**, hosts the pipeline in-request before
returning; when the mode is `worker` the route returns 202 with `status:
queued` and constructs no runner (`tests/invariants/
test_knowledge_api_never_executes_jobs.py`).

### 11.4 Enqueue-only API and CLI; supersession

- `POST .../train`: **409 only while a job for the source is `running`**. A
  `queued` job is marked `superseded` (`superseded_by` = the new job) in the
  same transaction that inserts the new queued row, under the existing
  `FOR UPDATE` on the source row; the response is 202 with the new job. (Was:
  409 for `queued|running`. A queued job has never been claimed, so nothing
  is lost; a running job holds a lease and is mid-flight.) The superseded job
  is terminal and pollable.
- `python -m enterprise_support_agent.knowledge.sync_due`: selects
  `knowledge_sources WHERE schedule_enabled AND next_sync_at <= now() AND
  disabled_at IS NULL` and inserts one `kind='source_sync'` queued job per
  source with `INSERT … ON CONFLICT (source_id) WHERE status IN
  ('queued','running') DO NOTHING`; prints the count; exit 0. It imports no
  stage code. The compose `scheduler` service runs
  `knowledge.sync_scheduler`, which sleeps until the next
  `KNOWLEDGE_SYNC_DUE_AT` and calls the same enqueue function. A K8s CronJob
  replaces it in Phase 7.
- `POST /knowledge/sources/{sid}/sync` and `POST /knowledge/sync`
  (`source_sync` / `agent_sync` enqueue routes) are **not** part of this
  amendment — they land with TASK-0015/0016's amendments. A worker that
  claims such a row before then fails it with `unsupported_job_kind`.

### 11.5 Proofs this amendment binds

Worker claims a queued job after an API restart (headed e2e: `docker compose
restart app` between the click and the claim); expired lease recovered by a
second worker instance and refused while the first heartbeats (infra);
idempotent re-run of a half-staged version produces the identical chunk set
(infra); attempts exhausted → failed, pointer untouched (infra); `sync_due`
enqueues exactly the due set and never executes, twice-run and concurrent
(infra); train||train supersedes queued / 409 running (api); inline refused
outside development|test (unit); the API process executes nothing in worker
mode (static invariant); the single CAS write site survives (static
invariant); the UI polls to `succeeded` through the worker and renders
`superseded` as terminal (headed).

## 12. Amendment (2026-08-28, TASK-0011): file storage foundation

*Plan mapping: `docs/phase2-remaining-plan.md` rev 2 §1 assigns this
amendment the label "§9"; §11 above is TASK-0010's amendment by the same
next-free-number rule, so this one is §12. ADR 0039 records the decision.
Migration `0009_knowledge_files_and_blobs`; `0008` is applied and immutable.*

**Scope.** Raw bytes get exactly one home (a blob store behind a streaming
port), a Postgres ledger row with an explicit lifecycle, a workspace quota
metered under a row lock, a reconciler job that repairs every non-terminal
state, hardened download, and two storage summary scopes. Parsing,
MIME/magic policy and malware scanning are TASK-0012; the upload UI is
TASK-0013. Nothing in §1–§11 is edited; every change below is additive.

### 12.1 Domain (migration `0009`)

    KnowledgeSource.source_type   'text' | 'qa' | 'file'   -- CHECK widened; URL is a later amendment

    SourceVersion (file version; new NULLABLE columns, NULL for text|qa)
      file_name    text      -- normalised + sanitized (12.6); never a path
      mime_type    text      -- the declared Content-Type of the part (policy is TASK-0012)
      byte_size    bigint    -- actual raw bytes
      blob_id      uuid      REFERENCES knowledge_blobs (id)
      blob_sha256  text      -- over the RAW bytes: provenance of the original object
      scan_status  text      CHECK IN ('pending','clean','flagged','skipped')  -- 'pending' here
      scan_engine  text
      -- content: the extracted, sanitized text (TASK-0012's parse feeds finalize);
      --          '' with status 'staged' until then. content_sha256 over that text.

    knowledge_blobs                       -- the ledger; one row per object
      id uuid PK, workspace_id uuid NOT NULL, agent_id uuid NOT NULL,
      source_version_id uuid NULL REFERENCES knowledge_source_versions (id),
      key text NOT NULL UNIQUE,           -- opaque, UUID-derived; no user text
      expected_bytes bigint NOT NULL, actual_bytes bigint NULL, sha256 text NULL,
      content_type text NOT NULL,
      state text NOT NULL CHECK IN ('reserved','written','finalized','orphaned','deleted'),
      created_at timestamptz NOT NULL, finalized_at timestamptz NULL

    workspace_storage                     -- the single quota counter
      workspace_id uuid PK REFERENCES workspaces (id),
      used_bytes bigint NOT NULL CHECK (used_bytes >= 0),
      quota_bytes bigint NOT NULL CHECK (quota_bytes > 0),
      updated_at timestamptz NOT NULL

    ingestion_jobs
      kind CHECK widens to ('train','source_sync','agent_sync','blob_reconcile')
      source_id becomes NULLABLE with CHECK (kind = 'blob_reconcile' OR source_id IS NOT NULL)
      partial unique index ux_ingestion_jobs_one_open_reconcile ON (kind, queue)
        WHERE kind = 'blob_reconcile' AND status IN ('queued','running')
        -- in-task revision 2026-08-29: was ON ((kind)) alone; at most one open
        -- reconcile row PER QUEUE, so a per-test queue (§11.1) owns its own
        -- partition and the live scheduler's row on the deployed queue cannot
        -- collide with it (EXP-0012). 0009 is edited in place (downgrade →
        -- edit → upgrade; MANIFEST re-pinned) exactly as 0008 was in TASK-0010.

- **Immutability trigger extended.** `0006`'s trigger function enumerates
  columns explicitly; `0009` replaces it so `file_name`, `mime_type`,
  `byte_size`, `blob_id` and `blob_sha256` are immutable like `content`.
  `scan_status` and `scan_engine` are deliberately **left mutable**: TASK-0012's
  rescan job rewrites them on an existing version (recorded here so the
  omission is not mistaken for an oversight). `downgrade()` restores the
  `0006` function body, drops the columns/tables/index and restores the
  `0008` CHECKs — the review recipe is `alembic downgrade 0008 → RED →
  upgrade head`.
- **Blob lifecycle (closed transition table).** `reserved → written →
  finalized` is the upload path (12.3). `reserved|written → deleted` and
  `finalized → orphaned` are the reconciler's and only the reconciler's
  (12.4). There is no transition out of `orphaned` or `deleted` in this
  phase; a future hard-delete route is the only deletion path for a
  `finalized` object. Downloads (12.5) and training accept **only
  `finalized`**.
- **Sanitize-before-persist, restated.** §1's rule covers every **database
  row** derived from content: version `content`/`qa`/`file_name`, chunks,
  embeddings, audit `before`/`after`. The raw object under the blob store is
  the one recorded exception; `blob_sha256` is over raw bytes because it is
  provenance of the object, not content. No code path reads the raw object
  except the download stream (12.5) and, from TASK-0012, the parse stage;
  a static invariant pins that.
- **`Source` JSON** gains `file: {name, mime_type, byte_size, scan_status,
  blob_state} | null` (`null` for `text|qa`). `blob_state` is the ledger
  row's `state` for the latest version. No other field changes.
- **Train on a file source** (`POST …/train`, §6) is **409 `conflict`**
  while `source_type = 'file'` until TASK-0012 lands parsing: a file version
  has no extracted text, and activating it would serve a chunkless version
  (EXP-0010). No job row is created. `text|qa` behaviour is unchanged.

### 12.2 `BlobStore` port (`ports/blob_store.py`) and local adapter

    class BlobStore(Protocol):
        def open_write(self, key: str) -> AsyncContextManager[BlobWriter]   # write(bytes) -> None; aborts on exit-with-error
        def open_read(self, key: str) -> AsyncIterator[bytes]
        async def rename(self, src: str, dst: str) -> None                 # atomic on the local store
        async def delete(self, key: str) -> None                            # missing object is success (idempotent)
        async def stat(self, key: str) -> BlobStat | None                   # size; None when absent

There is **no `-> bytes` API** on the port and none may be added. Local-disk
adapter (`adapters/knowledge/blob_store_local.py`): root from
`KNOWLEDGE_BLOB_ROOT`, created `0700`, refused at construction if the root
is or resolves through a symlink; keys are `<uuid[:2]>/<uuid>` with a
`.tmp` suffix for temporary keys — never user text; every open uses
`O_NOFOLLOW` and a `realpath` containment check against the root; `rename`
is `os.rename` (atomic within one filesystem); `delete` of a missing key
returns normally. An S3-compatible adapter is a Phase 7 config change
behind the same port.

### 12.3 Upload protocol and routes

    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources/upload            editor+  201 Source
    PUT  /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources/{sid}/upload      editor+  200 Source (version N+1)

Both take `multipart/form-data` with a `title` field (POST only; §1's rules)
and one `file` part carrying `filename` and `Content-Type`. Membership is
resolved by `require_membership("editor")` before the body is read.

1. **Pre-read refusals.** `Content-Length` is **required** — a request
   without one is `411`, because the reservation needs an upper bound before
   any byte is read. `Content-Length > KNOWLEDGE_UPLOAD_MAX_BYTES` is `413
   upload_too_large` **before any body byte is read**.
2. **Reserve** — one transaction: `INSERT … workspace_storage ON CONFLICT DO
   NOTHING` (row created with `quota_bytes = KNOWLEDGE_STORAGE_QUOTA_BYTES`
   on first use), `SELECT … FOR UPDATE` on that row, refuse `409
   storage_quota_exceeded` when `used_bytes + expected_bytes > quota_bytes`
   (no blob row is written), else insert the blob row `reserved` with
   `expected_bytes = Content-Length` and `used_bytes += expected_bytes`.
   Two concurrent uploads serialise on this lock and **cannot both pass**.
3. **Stream** the `file` part from `request.stream()` through a multipart
   parser to `open_write(<temp key>)`, counting bytes and hashing; the
   routes never call `request.form()` or accept `UploadFile` (Starlette
   would spool the whole body first, defeating mid-stream refusal). A part
   exceeding `expected_bytes` or `KNOWLEDGE_UPLOAD_MAX_BYTES` is refused
   `413` **mid-stream**: the temp object is deleted and the reservation
   released (step 6). Limits are refused, never clamped.
4. **Written** — blob row `written` with `actual_bytes`, `sha256`.
5. **Processing** — TASK-0012's parse/scan produce the extracted text and
   scan metadata here; in this task the result is `content = ''`,
   `scan_status = 'pending'`, `scan_engine = NULL`.
6. **Finalize** — one transaction: `rename(temp → final)` issued inside the
   transaction immediately before commit; the version row (file columns,
   `status = 'staged'`); for POST the source row (`source_type = 'file'`);
   the audit event `knowledge_source.upload` (`after` = sanitized metadata
   only); blob row `finalized`, `source_version_id`, `finalized_at`;
   `used_bytes` adjusted by `actual_bytes − expected_bytes`. A failure
   between steps 2 and 6 leaves the row `reserved|written` for the
   reconciler; **release** (any refusal after reserve) is one transaction:
   blob row `deleted`, `used_bytes −= expected_bytes`, temp object deleted,
   and the audit event `knowledge_source.upload_refused` with **exactly**
   `{reason_kind, byte_size, mime_declared}` — never the filename or any
   content.

`reason_kind` is a closed set in `adapters/knowledge/errors.py`:
`upload_too_large`, `storage_quota_exceeded`, `length_required`,
`multipart_invalid`, `blob_not_available`. Every refusal is a translated
`AppError` with a support code (§2.1's policy).

### 12.4 Reconciler — a job kind on its own queue

The reconciler is `kind = 'blob_reconcile'` on `ingestion_jobs`, executed
**only** by a worker whose `KNOWLEDGE_JOB_QUEUE` equals
`KNOWLEDGE_BLOB_RECONCILE_QUEUE` (compose service `reconciler`: the worker
image and command with that queue). The train worker never sees it (§11.1's
queue partition); the claim statement's join to `knowledge_sources` becomes a
`LEFT JOIN`, and `ClaimedJob.workspace_id/agent_id` are `None` for this kind.

- **Enqueue** — `knowledge/blob_reconcile.py::enqueue_blob_reconcile`
  inserts one queued row (`requested_by` = the seeded system user, `queue` =
  the reconcile queue, `source_id NULL`) with `ON CONFLICT DO NOTHING` under
  the partial unique index — at most one open reconcile row. Callers: the
  CLI `python -m enterprise_support_agent.knowledge.blob_reconcile` (prints
  the job id or `already queued`, exit 0) and `knowledge/sync_scheduler.py`,
  which now also fires it every `KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS`.
  Neither imports stage code (INV-KNOW-0004 covers both).
  *In-task revision 2026-08-29:* a reconcile row may carry an optional
  **workspace scope** in `progress` (`{"workspace_id": "<uuid>"}`, else
  `{}`); the CLI exposes it as `--workspace <uuid>`, the scheduler never
  sets it, and the stages below filter every ledger query by it when
  present. Motivation: a reconcile spans workspaces by design, so a test
  (or an operator repairing one tenant) that runs the reconciler with a
  store that cannot see other tenants' objects must not sweep — and
  orphan — their rows (EXP-0012's partition rule; EXP-0013).
- **Stages** (`adapters/knowledge/blob_reconciler.py`, dispatched by
  `ingestion_pipeline.run_claimed_job` on kind; `SUPPORTED_JOB_KINDS` gains
  `blob_reconcile`), every one idempotent and per-row transactional:
  1. for each `reserved|written` row with `created_at < now() −
     KNOWLEDGE_BLOB_ORPHAN_AGE_SECONDS`: lock the row, re-check state and
     age, `delete(temp key)` **and** `delete(final key)` (a crash between a
     finalize's rename and its commit leaves the object under the final
     key), state `deleted`, `used_bytes −= expected_bytes`;
  2. for each `finalized` row: `stat(final key)`; when absent, state
     `orphaned` (the object is never deleted by the reconciler — a
     `finalized` object → deleted is not a transition it owns);
  3. write `knowledge.blob_reconcile` `{released, deleted, orphaned}` as the
     system actor in the job-success transaction — **one event per touched
     workspace** (`audit_events.workspace_id` is `NOT NULL`, migration
     0003; a reconcile spans workspaces), none when nothing was touched.
     The job-success write is `mark_job_succeeded` (lease-guarded like
     `mark_job_failed`; `activate_version` remains the only success path
     for `train`).
  A row younger than the orphan age is never touched, so an in-flight upload
  cannot lose its temp object; `KNOWLEDGE_BLOB_ORPHAN_AGE_SECONDS` must
  exceed `KNOWLEDGE_JOB_LEASE_SECONDS` (Settings refuses otherwise).
  Running twice changes nothing the second time.

### 12.5 Download

    GET /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources/{sid}/versions/{vid}/download   editor+

The version must belong to the source, agent and workspace or the response
is the identical `404` a nonexistent agent returns. Only a `finalized` blob is
served; any other state is `409 blob_not_available`. One transaction reads
the blob row `FOR SHARE` and writes `knowledge_source.download`
`{version_id, byte_size}` before the stream starts. The response is
`StreamingResponse` over `open_read(final key)` with `Content-Type` = the
stored `mime_type`, `Content-Length` = `byte_size`,
`X-Content-Type-Options: nosniff`, and `Content-Disposition: attachment;
filename="<ascii fallback>"; filename*=UTF-8''<RFC 5987 encoded file_name>`
built by one header function that handles control characters, quotes and
non-ASCII for every input. A missing object after the state check is a
`404` with a logged support code, never a traceback.

### 12.6 Filename policy

`adapters/knowledge/filenames.py::normalise_filename`: NFC-normalise; strip
the directory part and every control character (`< 0x20`, `0x7f`); collapse
whitespace; cap at `KNOWLEDGE_FILENAME_MAX_CHARS` (env, positive); a result
that is empty becomes the documented placeholder `upload`; then pass through
`adapters/knowledge/sanitizer.py` (PII in a filename is PII). The result is
what is stored, listed and echoed in the download header. A filename is
never part of a storage key.

### 12.7 Storage summaries (plan §10 R7 — two scopes)

    GET /api/v1/workspaces/{ws}/agents/{aid}/knowledge/storage     viewer+
        {finalized_bytes, version_count}                            -- this agent, finalized rows only
    GET /api/v1/workspaces/{ws}/storage                             admin+
        {used_bytes, quota_bytes, finalized_bytes,
         by_agent: [{agent_id, finalized_bytes, version_count}]}    -- workspace totals; by_agent only agents the caller can read

`finalized_bytes` is the sum over `finalized` rows ("stored files" in the
UI); `used_bytes` on the workspace scope includes live reservations and is
labelled separately. Both are read-only (no audit event) and are
workspace-scoped through `require_membership`.

### 12.8 Settings (`api/config.py`; documented in `.env.example`)

    KNOWLEDGE_BLOB_ROOT                      path; created 0700; refused if a symlink (default: ./var/blobs)
    KNOWLEDGE_UPLOAD_MAX_BYTES               positive (default 26214400 = 25 MiB)
    KNOWLEDGE_STORAGE_QUOTA_BYTES            positive; >= KNOWLEDGE_UPLOAD_MAX_BYTES (default 1073741824 = 1 GiB)
    KNOWLEDGE_FILENAME_MAX_CHARS             positive (default 200)
    KNOWLEDGE_BLOB_RECONCILE_QUEUE           non-empty (default "blob_reconcile"); read by ENQUEUERS only
                                             (app, scheduler, CLI). A worker claims from KNOWLEDGE_JOB_QUEUE;
                                             the compose `reconciler` is a worker whose KNOWLEDGE_JOB_QUEUE is
                                             this value, so the two legitimately coincide in that process
                                             (in-task revision 2026-08-28: an earlier "!= KNOWLEDGE_JOB_QUEUE"
                                             rule was unsatisfiable for the reconciler itself and is withdrawn)
    KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS positive (default 300)
    KNOWLEDGE_BLOB_ORPHAN_AGE_SECONDS        > KNOWLEDGE_JOB_LEASE_SECONDS (default 3600)

Defaults live in `api/config.py`'s docstring and `.env.example`, never as a
literal at a call site; the drift test pins them. `python-multipart` joins
`[project.dependencies]` (the multipart parser); compose gains the
`reconciler` service and a `blobs` volume mounted at `KNOWLEDGE_BLOB_ROOT`
for `app` and `reconciler`.

### 12.9 Proofs this amendment binds

Editor 201/200, viewer 403, non-member 404, no cookie 401 on upload (api);
413 pre-read and mid-stream with temp object deleted and reservation
released; 411 without `Content-Length` (api); 409 over quota under the row
lock and upload||upload cannot both pass (infra); no raw bytes in any
Postgres row and filename sanitized (api); no `request.form()`/`UploadFile`
and no `-> bytes` on the port (static); finalize is one transaction — a
failure injected before it leaves `written`, no version row (infra);
trigger immutability of the file columns with scan columns writable
(infra); `upload_refused` audit shape (api); train on a file source 409
(api); Settings refusals (unit); reconciler releases old reservations,
orphans missing objects, never touches young rows or finalized objects,
converges on re-run, train worker never claims it, at most one open row,
scheduler and CLI enqueue only (infra + static); download bytes identical,
headers, roles, non-finalized 409, symlink refused (api + unit); storage
scopes and roles (api); API-driven upload → list → download → quota refusal
→ cross-tenant 404 in a real browser session (headed and headless).

## 13. Amendment (2026-08-29, TASK-0012): secure file processing

*Plan mapping: `docs/phase2-remaining-plan.md` rev 2 §1 assigns this
amendment the label "§10"; §12 above is TASK-0011's amendment by the same
next-free-number rule, so this one is §13. ADR 0041 records the decision
(0040 stays reserved for TASK-0014's SSRF kernel). Migration
`0010_knowledge_scan_metadata`; `0009` is applied and immutable.*

**Scope.** A file source becomes trainable: the worker's train job gains
`scan → parse → sanitize` before `chunk` for `source_type = 'file'`;
parsing runs in a resource-limited child process that returns text only;
a MIME/magic/encryption/polyglot/encoding/XML policy runs before the
child; malware scanning is a port whose result is state on the version
row; a `rescan` job kind rewrites that state after a signature update;
download refuses a flagged version. The upload UI and the scan-status UI
are TASK-0013. Nothing in §1–§12 is edited; every change below is
additive — with one recorded supersession: ADR 0039 §2.5's sentence "feed
the parse result into finalize, never `UPDATE content` afterwards" is
replaced by 13.2's one-shot (plan rev 2 §4 moved parsing off the request
path after that sentence was written). §12.3 step 5's result stays the
identity at upload time (`content = ''`, `scan_status = 'pending'`).

### 13.1 Domain (migration `0010`)

    SourceVersion (file version; two more NULLABLE columns, NULL for text|qa)
      scan_signature_version  text         -- engine's signature/database version at scan time
      scanned_at              timestamptz  -- when the recorded scan_status was written
      -- scan_status, scan_engine, scan_signature_version, scanned_at are the FOUR
      -- mutable columns of a version (12.1 named the first two). Everything
      -- else stays frozen by the trigger, except 13.2's one-shot.

    ingestion_jobs
      kind CHECK widens to ('train','source_sync','agent_sync','blob_reconcile','rescan')
      CHECK ck_ingestion_jobs_rescan_has_version (kind <> 'rescan' OR source_version_id IS NOT NULL)
      -- a rescan row always names its source AND version, like train (0008's CHECK)

- **Immutability trigger: one-shot allowance.** `0010` replaces
  `knowledge_source_versions_guard()` again (the `0009`-edits-`0006`
  precedent): `content` and `content_sha256` may change **together,
  once** — only when `OLD.content = ''`, `NEW.content <> ''`,
  `OLD.blob_id IS NOT NULL` and `OLD.status = 'staged'` (and
  `NEW.status = OLD.status`). Every other change to either column, a
  change on a `text|qa` version (`blob_id IS NULL`), a change on an
  `active|superseded|failed` version, and a second change after the
  one-shot are rejected exactly as before. `scan_signature_version` and
  `scanned_at` join `scan_status`/`scan_engine` outside the frozen list.
  `downgrade()` restores `0009`'s function body verbatim, drops the two
  columns and the rescan CHECK, and restores `0009`'s `kind` CHECK — the
  review recipe is `alembic downgrade 0009 → RED → upgrade head`;
  `tests/harness/test_migration_immutability.py`'s MANIFEST pins `0010`.
- **Kind-blind open-job index, recorded.** `0008`'s
  `ux_ingestion_jobs_one_open_per_source` is `ON (source_id) WHERE status
  IN ('queued','running')`. An open `train` and an open `rescan` on one
  source are therefore mutually exclusive by construction; 13.5's route
  answers `409` rather than superseding.
- **`Source.file` JSON** gains `scan_engine`, `scan_signature_version`,
  `scanned_at` (`null` until scanned). No other field changes.
- **Train on a file source** (`POST …/train`, §6): §12.1's `409` is
  **withdrawn**. A file source enqueues a `train` job exactly like
  `text|qa`; only the job's stages differ (13.4). The chunkless-active
  trap that `409` guarded (EXP-0010) is closed instead by 13.4's
  `empty_extraction` failure.

### 13.2 The one-shot content write

    async def record_parse_result(
        self, version_id, *, content: str, content_sha256: str,
        job_id, lease_owner, now,
    ) -> bool

One statement, one transaction: `UPDATE knowledge_source_versions SET
content = :content, content_sha256 = :sha WHERE id = :vid AND content =
'' AND status = 'staged' AND blob_id IS NOT NULL AND EXISTS (SELECT 1 FROM
ingestion_jobs WHERE id = :job_id AND lease_owner = :owner AND status =
'running')`. `True` on one row, `False` on zero — the caller (13.4's
parse stage) treats `False` as "already parsed by an earlier claimant"
when the re-read row's `content <> ''`, and as a lost lease otherwise.
`content` is the **sanitized** extracted text (`adapters/knowledge/
sanitizer.py`, §1's rule) and `content_sha256` is over that text, so ADR
0003's hash short-circuit in the chunk stage compares like with like. This
is the **only** `UPDATE` of `knowledge_source_versions.content` anywhere
under `src/`; a static invariant pins it (13.7). `record_scan_result`
(same guard shape, no CAS) writes the four scan columns.

### 13.3 Parser sandbox and policy

    adapters/knowledge/parser_sandbox.py
      parse_in_child(data: bytes, mime_type: str, *, timeout_s: int, memory_mb: int,
                     max_chars: int, max_pages: int, max_decompressed_bytes: int)
          -> str | ParseError
      ParseError(kind: _Kind, detail: int)      -- frozen; no message text

- **Isolation.** One child per call from a `multiprocessing` **spawn**
  context (never fork); `resource.setrlimit(RLIMIT_AS, memory_mb)` (falling
  back to `RLIMIT_DATA`) and `setrlimit(RLIMIT_CPU, timeout_s)` applied in
  the child **before** any parser library import; the parent joins with
  `timeout_s` wall-clock,
  then kills and reaps (also on the caller's cancellation); the parent
  reads at most `max_chars` from the pipe. The child receives bytes, the
  MIME type and the numeric limits — never a blob key, a `BlobStore`, a
  DSN or `Settings`; it opens no network socket. Every limit is a required
  keyword parameter with **no default**; the caller passes Settings. A
  killed child is `ParseError(parse_timeout)`; an rlimit breach or an
  over-cap output `parse_limit_exceeded`; a non-zero exit with no value
  `internal`. `subprocess`, `multiprocessing` and `resource` are imported
  **only** in this module under `adapters/knowledge/` and `api/`.
- **Policy** (`parser_policy.py`, in the parent, before the child;
  refuse, never clamp): declared `mime_type` ∈ allow-list `{text/plain,
  text/markdown, text/csv, text/html, text/xml, application/xml,
  application/json, application/pdf,
  application/vnd.openxmlformats-officedocument.wordprocessingml.document,
  application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,
  application/zip}` else `unsupported_media_type`; magic bytes must agree
  with the declared type (text types: no binary signature and decodable)
  else `content_type_mismatch` (polyglots included); an encrypted PDF or
  DOCX is `content_encrypted`; a ZIP's member sizes are summed against
  `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES` **before** any extraction and a
  nested archive is refused — both `parse_limit_exceeded`; a PDF over
  `KNOWLEDGE_PARSE_MAX_PAGES` is `parse_limit_exceeded`; text is decoded by
  a bounded detector (UTF-8/UTF-16 BOMs, then a capped-sample heuristic)
  and re-encoded UTF-8; HTML/XML are parsed with entity expansion disabled
  and external entities forbidden (`defusedxml` or equivalent). Extracted
  text is data only. Output over `KNOWLEDGE_PARSE_MAX_CHARS` is
  `parse_limit_exceeded`.

### 13.4 Train stages for a file source

`ingestion_pipeline.run_claimed_job`, `kind = 'train'`, when the source
is `file` (the ONE stage implementation — INV-KNOW-0002; `text|qa` paths
are unchanged):

1. **Load** the version; require its blob `finalized` (else
   `blob_not_available`).
2. **Read** — `adapters/knowledge/file_processing.py` is the second and
   last `open_read` caller (INV-KNOW-0005's allowlist gains it in the same
   group). It buffers at most `byte_size` bytes in worker memory and
   rejects a longer stream (`internal`); this bounded buffering in the
   worker is the recorded exception to the streaming posture. No
   repository method receives `bytes`.
3. **Scan** — `MalwareScanner.scan(data) -> ScanResult{status, engine,
   signature_version}`; `record_scan_result` writes the four columns.
   `flagged` → `mark_job_failed(malware_flagged)`, audit
   `knowledge_source.scan_flagged {version_id, scan_engine,
   scan_signature_version}`, **stop** (the parser never sees the bytes).
   Engine unreachable → `scanner_unavailable` unless
   `KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY = skip` (then `skipped`).
4. **Parse** — if the row's `content <> ''` (a re-claim after an earlier
   claimant parsed), skip to 6. Else policy (13.3), then
   `parse_in_child(...)`; a `ParseError` → `mark_job_failed(kind)`.
5. **Sanitize + write** — `sanitize(text)`; empty after sanitize →
   `mark_job_failed(empty_extraction)` (a chunkless version is never
   activated); else `record_parse_result` (13.2); `False` with
   `content <> ''` on re-read → continue; `False` otherwise → lost lease,
   stop writing (INV-KNOW-0003).
6. **Chunk → embed → stage → activate** — the existing stages over the
   re-read version's `content`; `activate_version`'s CAS is unchanged.

Every failure above is one `mark_job_failed` through `translate` (§2.1;
`tests/invariants/test_job_errors_are_translated.py`). The
`IngestionFailureKind` closed set gains `malware_flagged`,
`scanner_unavailable`, `parse_timeout`, `parse_limit_exceeded`,
`content_encrypted`, `content_type_mismatch`, `unsupported_media_type`,
`empty_extraction` — the plan's "`content_unprocessable: encrypted`" is
rendered as the distinct kind `content_encrypted` so each persisted
message is static per kind.

### 13.5 Malware scanner port, adapters, rescan

    class MalwareScanner(Protocol):
        async def scan(self, data: bytes) -> ScanResult      # ScanResult(status: 'clean'|'flagged'|'skipped', engine: str, signature_version: str | None)

Adapters: `malware_scanner_none.py` (returns `skipped`, engine `none`;
`Settings` refuses `KNOWLEDGE_MALWARE_SCANNER = none` outside
`development|test` unless `KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY = skip` is
explicit) and `malware_scanner_clamd.py` (clamd `INSTREAM` over
`KNOWLEDGE_CLAMD_HOST:KNOWLEDGE_CLAMD_PORT`, `VERSION` for the signature
version; compose **profile `clamd`** adds the `clamav/clamav` service and
its signature volume; the worker's `KNOWLEDGE_MALWARE_SCANNER = clamd`
under that profile). Discovery (`tests/invariants/_discovery.py`
`provider_adapters`) sees the port and both adapters structurally; neither
is reachable from `create_app()` — the worker constructs the adapter.

    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources/{sid}/versions/{vid}/rescan   admin+   202 IngestionJob

Enqueue-only (INV-KNOW-0004's shape; the route module imports no stage
code): one transaction inserts a `kind = 'rescan'` row (`source_id`,
`source_version_id`, `requested_by` = the admin, `queue =
KNOWLEDGE_JOB_QUEUE`, `attempt`/`max_attempts` as §11.1) and audits
`knowledge_source.rescan_requested {version_id}`. `409 conflict` while any
job is open for the source (13.1's kind-blind index; no supersession, no
row). **The train side is symmetric:** §11.4's supersession by
`create_ingestion_job` becomes kind-aware — a train enqueue supersedes
only a *queued `train`* row; while a `rescan` row is open
(`queued|running`) for the source, `POST …/train` is `409 conflict` and
creates no row. Neither kind ever supersedes the other. `404` for a
version outside the source/agent/workspace or a non-file
version, identical to a nonexistent agent. The worker runs a rescan as
**steps 1–3 only** (`SUPPORTED_JOB_KINDS` gains `rescan`): the four scan
columns are rewritten; `content`, `content_sha256`, `status` and chunks
are untouched; success is `mark_job_succeeded` with audit
`knowledge.rescan {version_id, scan_status}`. A rescan that flags an
**active** version leaves it active (no automatic deactivation — that
would be a second write site for `active_version_id`; deferred with that
reason in ADR 0041) and audits `scan_flagged`; 13.6 withholds its bytes.

### 13.6 Download of a flagged version

`GET …/versions/{vid}/download` (§12.5) additionally refuses
`scan_status = 'flagged'` with `409 blob_not_available`, in the same
`FOR SHARE` transaction as the blob-state check and **before** any byte
is read; it writes `knowledge_source.download_refused {version_id,
reason_kind: malware_flagged}` instead of `knowledge_source.download`.
`pending|clean|skipped` download exactly as §12.5 — §12.9's download
proofs are unchanged. A download whose read committed before a rescan
flagged the version streams to completion (recorded accepted race; the
next request is refused).

### 13.7 Settings (`api/config.py`; documented in `.env.example`)

    KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES   positive (default 209715200 = 200 MiB)
    KNOWLEDGE_PARSE_MAX_PAGES                positive (default 500)
    KNOWLEDGE_PARSE_MAX_CHARS                positive; <= KNOWLEDGE_MAX_CONTENT_CHARS (default = that cap's default, 200000;
                                             in-task revision 2026-08-29: the plan's 2 M would violate the <= rule)
    KNOWLEDGE_PARSE_TIMEOUT_S                positive; < KNOWLEDGE_JOB_LEASE_SECONDS (default 30; in-task revision
                                             2026-08-29: the plan's 60 is not strictly below the 60 s lease default)
    KNOWLEDGE_PARSE_MEMORY_MB                positive (default 512)
    KNOWLEDGE_PARSE_MEMORY_ENFORCEMENT       rlimit | none (default rlimit; `none` REFUSED outside development|test,
                                             no escape hatch). In-task revision 2026-08-29 — memory enforcement
                                             policy: Darwin/arm64 refuses RLIMIT_AS and RLIMIT_DATA in a fresh
                                             process (`ValueError: current limit exceeds maximum limit`), so the
                                             reference dev host cannot install a memory ceiling at all. Under
                                             `rlimit` the child installs RLIMIT_AS, falls back to RLIMIT_DATA, and
                                             fails closed (ParseError internal, parser never runs) if neither
                                             installs; the worker probes this ONCE at start
                                             (`parser_sandbox.probe_memory_enforcement()`) and refuses to start
                                             when the policy is `rlimit` and the probe fails. Under `none` only the
                                             memory rlimit is skipped — RLIMIT_CPU and the wall-clock kill always
                                             apply. `parse_in_child` takes `memory_enforcement` as a required
                                             keyword parameter. ParseError(internal) carries a named `detail`
                                             code (no ceiling / child crashed / no value / stream overrun).
    KNOWLEDGE_MALWARE_SCANNER                none | clamd (default none; none refused outside
                                             development|test unless the policy below is skip)
    KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY     refuse | skip (default refuse)
    KNOWLEDGE_CLAMD_HOST / KNOWLEDGE_CLAMD_PORT  non-empty / positive (defaults clamd / 3310); read only when the scanner is clamd

Defaults live in `api/config.py`'s docstring and `.env.example`, never as a
literal at a call site; the drift test pins them. Parser libraries
(`pypdf`, `python-docx`, `openpyxl`, `defusedxml`, `beautifulsoup4`) join
`[project.dependencies]`; they are imported **only inside the child's
entry point** (13.3).

### 13.8 Proofs this amendment binds

Editor 202 on train for a file source, viewer 403, non-member 404, no
cookie 401 (api); the worker's stages populate content once, scan columns,
chunks and activation on a real upload (infra); policy refusals —
allow-list, magic mismatch/polyglot, encrypted PDF/DOCX, nested archive and
over-cap decompression, pages, chars — each a translated kind with the
version still staged (unit); timeout kill, memory rlimit, crashed child →
`ParseError` only, parent survives, no orphaned pid (unit); XML entity
bomb / external entity inert; encoding re-coded (unit); empty extraction
fails before activation (api); scanner before parser, flagged never parsed,
`scan_flagged` audited, `none` → `skipped` (api); clamd clean/flagged with
signature version, unreachable → `scanner_unavailable` or `skipped` by
policy (infra); no route calls the parser — `parse_in_child` /
`process_file_bytes_for_version` have no call site outside the stage
modules, and the API reaches stages only through the guarded inline
runner (static; INV-KNOW-0004);
`subprocess|multiprocessing|resource` only in `parser_sandbox.py` (static);
`open_read` allowlist = download route + `file_processing.py`; no
`bytes`-typed repository parameter; parser output crosses `sanitize` before
the write (static); trigger one-shot: `'' → text` once on a staged file
version, rejected twice / on `text|qa` / on active (infra);
`record_parse_result` is the only `content` UPDATE site and is CAS-shaped
(static); lease-guarded scan/parse writes and re-claim convergence (infra);
train‖rescan mutual exclusion 409 and rescan 202/403/404/audit (api); rescan
rewrites scan columns only, flagged active stays active (infra); download
of a flagged version 409 with `download_refused`, others unchanged (api);
Settings refusals and the drift test (unit); browser: API-driven upload of
text and PDF fixtures → Train → file block shows scan status → preview
returns extracted chunk text; malicious/oversized/encrypted fixtures end in
a failed job with the translated kind and no preview chunks (headless via
INV-QA-0002's exact command, and headed).

## 14. Amendment (2026-08-29, TASK-0014): URL security kernel

*Plan mapping: `docs/phase2-remaining-plan.md` rev 2 §1 (line 68) assigns this
amendment the label "§11", and §6 (line 273) names "ADR 0039 (outbound fetch
posture)". Both labels are stale. §13 above is TASK-0012's amendment by the
next-free-number rule, so this one is §14; and `ADR/0039-blob-ledger-and-file-
storage-posture.md` is TASK-0011's, already Accepted, so the decision record
here is **ADR 0040** (which `TASK-0012.analysis.yaml` already reserved for
this task's SSRF kernel). **No migration**: TASK-0014 adds no schema — the
plan's §1 table (line 69) assigns `0011_knowledge_pages` to TASK-0015, and
`0010` is applied and immutable. Nothing in §1–§13 is edited; every clause
below is additive. §13.6's `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES` is reused
by §14.8 rather than duplicated.*

**Scope.** The service gains the ability to fetch a URL a tenant named. That
is an outbound-egress capability, and every clause below exists because the
host in a crawl seed, and the `Location:` header a hostile origin returns,
are attacker-controlled inputs that reach a socket. This amendment fixes the
fetch posture (§14.1–§14.5), the canonical form a URL is reduced to
(§14.6), the robots and sitemap rules (§14.7–§14.8), and the `crawl_config`
shape (§14.9) that TASK-0016 will persist and validate at a route. TASK-0014
ships **no route and no rendered surface**: it is a kernel the crawl work in
TASK-0015/0016 is built on. Revision 1's env allowlist bypass and its
`respect_robots` override are both **withdrawn** here (§14.1, §14.7) — the
external review found the second to be a direct contradiction of §14.7's own
sentence.

### 14.1 Fetch posture — one trusted boundary

There is exactly **one** outbound-egress component, `SafeHttpFetcher`, and it
owns resolution **and** connection. It resolves the host through an injected
`Resolver`, classifies every candidate address (§14.2), and only then opens
the socket through an injected `Connector` — to the address it approved
(§14.3).

Naming a policy function that a caller could call and then connect
independently is **forbidden by this contract**. A "check the URL is safe"
predicate exposed separately from the connect is not a weaker version of this
design; it is the DNS-rebinding defect itself, because the address that
answered the check and the address the socket reaches are then two different
lookups. The address the connector is given is the *same value* the policy
approved, so there is no time-of-check/time-of-use window at the application
level.

**No runtime bypass.** Revision 1's env allowlist ("permit these hosts in
development") is withdrawn: an env var that disables the policy makes the
production code path untested, because every test that exercises the success
path would then exercise the bypass instead. The success path is proven by
**injecting** a `Resolver` that returns a public address and a `Connector`
that connects to a local test server. The policy code path is byte-for-byte
the production one; only the two injected dependencies differ. The refusal
path is proven by the adversarial address table (≥ 40 cases, §14.2) and by
the real resolver against a host that resolves to loopback.

### 14.2 Address policy

A resolved candidate address is **forbidden** when it falls in any of:
loopback, link-local, RFC1918 private, IPv6 unique-local (ULA), multicast,
the cloud metadata address `169.254.169.254`, `::ffff:`-mapped forms of any
of the above, otherwise-reserved or unspecified or broadcast ranges, any
non-global address, and **ambiguous numeric forms** — decimal, octal, hex and
short-form IPv4 literals (`2130706433`, `0177.0.0.1`, `0x7f.1`, `127.1`) and
IPv6 literals carrying a zone id (`fe80::1%eth0`).

**Any forbidden candidate rejects the whole set.** A host that resolves to
one public and one loopback address is refused; picking the allowed one and
connecting to it would let an attacker who controls a DNS response decide,
per connection, which of the two answers the socket reaches.

The refusal reasons are a **closed vocabulary** — a fetch refused for an
address reason carries exactly one of:

    loopback | link_local | metadata | private | unique_local | multicast |
    reserved | unspecified | broadcast | mapped_forbidden |
    ambiguous_literal | zone_id | non_global

Closed, because an open reason string drifts into free text and the refusal
becomes unassertable in a test. A host that is an address *literal* is
classified without resolution; a host that is a name is resolved first and
every answer classified.

### 14.3 Connection pinning

The socket is opened to the **approved IP**. The original hostname is what is
sent in the `Host` header, what is used for TLS SNI, and what the server
certificate is verified against — pinning the address must not weaken
certificate verification, and a fetch that pinned the IP but then verified
the certificate against that IP would fail every legitimate HTTPS host and
tempt a later "just disable verification" fix.

**Ambient network configuration is disabled**: the HTTP client is constructed
with `trust_env=False`, so no `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`,
`NO_PROXY` or `.netrc` in the process environment may influence a fetch. A
proxy the policy did not approve is a second egress path, and the whole
posture of §14.1 is that there is exactly one.

### 14.4 Redirects

At most **5** hops (`KNOWLEDGE_CRAWL_MAX_REDIRECTS`, §14.10); the sixth is
refused rather than followed. Each hop's `Location:` is resolved against the
current URL and canonicalised (§14.6) **before** any policy runs, and then
the hop re-runs §14.1–§14.3 **in full** — admission, resolution,
classification of every candidate, and a fresh pinned connection. A hop is
not a continuation of an approved fetch; it is a new fetch that happens to
have been requested by a remote server.

Every hop must also land inside `allowed_domains` (§14.9). A redirect that
leaves the allowed set is refused and returns no body: the first hop being
allowed says nothing about where the origin chose to send the crawler next,
and following it would let any allowed host act as an open proxy into the
rest of the network.

### 14.5 URL admission

Before resolution, a URL is admitted only if:

- its scheme is `http` or `https` — every other scheme (`file:`, `gopher:`,
  `ftp:`, `data:`, `jar:`) is refused;
- it carries **no userinfo** (`http://allowed.example@169.254.169.254/`) —
  userinfo is refused outright rather than stripped, because a URL whose
  authority reads as one host and connects to another is not repairable into
  a safe one;
- its port is a member of `crawl_config.allowed_ports`, with the scheme
  default (80 for `http`, 443 for `https`) implicitly allowed;
- its host IDNA-normalises (a host that does not is refused, not guessed at);
- its trailing dot is stripped (`example.com.` and `example.com` are one
  host, and must not produce two different policy decisions).

### 14.6 Canonical form

A URL is reduced to its canonical form by these rules, **in this order**:

1. scheme lowercased;
2. host lowercased and IDNA-encoded (and its trailing dot stripped, §14.5);
3. the scheme's default port removed;
4. percent-encoding normalised (unreserved characters decoded, the remaining
   escapes upper-cased). Raw characters outside the RFC 3986 allowed set in
   path/query are percent-encoded before normalisation (owner decision,
   2026-08-29, TASK-0014.2 review);
5. dot-segments (`.`, `..`) resolved;
6. the fragment removed;
7. query keys sorted, with the tracking-parameter deny list below removed;
8. duplicates collapsed **by canonical form** — two inputs with the same
   canonical form are one page, and the first occurrence wins (order
   preserving).

The tracking-parameter deny list is **closed** and enumerated here, so the
code and this contract cannot drift:

    utm_source, utm_medium, utm_campaign, utm_term, utm_content, utm_id,
    utm_source_platform, utm_creative_format, utm_marketing_tactic,
    gclid, gbraid, wbraid, dclid, fbclid, msclkid, twclid, ttclid,
    igshid, mc_cid, mc_eid, yclid, _hsenc, _hsmi, vero_id, vero_conv,
    ref_src, ref_url, s_kwcid, mkt_tok, oly_enc_id, oly_anon_id,
    icid, spm, scm

Closed, because a *pattern* (`utm_*`) cannot be asserted against and would
silently swallow a future meaningful parameter; and because dedupe is only
meaningful if two crawlers agree on which parameters are noise.

Canonicalisation refusals are likewise a closed set of kinds, and a URL that
cannot be canonicalised (unsupported scheme, userinfo present, unparseable
host, bad IDNA) is refused rather than best-effort repaired.

### 14.7 robots.txt

`robots.txt` is fetched **through `SafeHttpFetcher` only** — it is a URL the
tenant's configuration named, so it gets the same policy as any other fetch;
a "just fetch robots directly" shortcut would be a second egress path.

It is requested and evaluated with a fixed User-Agent,
`EnterpriseSupportAgent-Crawler/1.0 (+<KNOWLEDGE_CRAWL_CONTACT>)` — the
contact is required (§14.10), because an unattributed crawler with no way to
be contacted is what gets a netblock banned.

It is fetched **once per host per sync** and cached for that sync's duration:
re-fetching per page would multiply requests against the origin, and caching
across syncs would ignore an operator who changed the file. A `Sitemap:` line
is resolved and canonicalised like any other URL (§14.6).

**Status semantics, fail-closed (amended in-task 2026-08-29, as implemented
by subtask .5).** What a `robots.txt` fetch *returns* decides the host's
posture for the rest of the sync:

- **404 or 410 → allow-all.** An absent `robots.txt` restricts nothing
  (RFC 9309 §2.3.1.3). This is the one case where a non-2xx opens the host.
- **403, any other 4xx, any 5xx → deny-all for that host, for this sync.**
  A robots file we are refused, or that the origin cannot serve, is not the
  same as one that does not exist; treating "I can't tell you the rules" as
  "there are no rules" is the wrong default when the fetch is outbound.
- **A redirect that leaves policy, or any `FetchRefused` → deny-all.** The
  policy refusals of §14.1–§14.5 reach this layer as `FetchRefused`, so a
  robots fetch that the address policy stopped denies the host rather than
  falling through to a permissive default.
- Only an actually-parsed 2xx body yields rules; the result records whether
  it was genuinely fetched, so "allowed because absent" and "allowed because
  the file said so" stay distinguishable.

The cache key is the **origin — (scheme, host, port)** — so exactly one
`robots.txt` fetch happens per origin per sync, with concurrent callers for
one origin collapsing onto that single fetch rather than racing into several.
Sitemap discovery is by `Sitemap:` lines only, each canonicalised (§14.6) and
**dropped if it leaves `allowed_domains`** — a `Sitemap:` line is not a
licence to leave the allowed set any more than a `<loc>` entry is (§14.8).

`respect_robots` is **always true**. Revision 1's per-source override is
withdrawn — it contradicted this section in the same document, and a
configurable "ignore robots" flag is a setting whose only purpose is to be
turned on. A fetch of a path robots disallows does not happen.

### 14.8 Sitemaps

A sitemap index may recurse to depth **≤ 2**
(`KNOWLEDGE_CRAWL_SITEMAP_MAX_DEPTH`, §14.10); a deeper index is not
followed. Compressed sitemaps are decompressed under
**`KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES`** — TASK-0012's cap, **reused
deliberately**, not a new knob: a gzip bomb served as a sitemap and a gzip
bomb inside an uploaded archive are the same defect with the same bound, and
two independently-tunable caps for one class is how one of them ends up
unset. Over the cap is a refusal, never a truncation.

Depth alone does not bound work: a shallow index may name arbitrarily many
sitemaps. Sitemap collection therefore also carries a **fetch budget**,
`max_fetches` (default 50) across one collection, and exceeding it is the
refusal `fetch_budget_exceeded` — a refusal, like every other limit in this
amendment, never a silent truncation of the URL set. Implemented in commit
`21c9ed1` as a `max_fetches` argument to sitemap collection (default 50),
counted across the whole collection so a wide index cannot spend the budget
in fetches before any URL cap applies.

Every way a sitemap entry or document can be rejected is a member of the
closed vocabulary `SITEMAP_PROBLEM_KINDS`, so a drop is always attributable
and assertable rather than a silent absence:

    canonicalisation_failed | cross_domain | decompression_refused |
    depth_exceeded | empty_loc | fetch_budget_exceeded | fetch_refused |
    malformed_xml | truncated_body

Closed for the same reason §14.2's `FORBIDDEN_REASONS` and §14.6's
canonicalisation kinds are: an open reason string drifts into free text and
the refusal stops being provable.

Sitemap `<loc>` entries whose host is not in `allowed_domains` are
**dropped** — a sitemap is remote input, and an origin that can list URLs
could otherwise enumerate the crawler across arbitrary hosts.

### 14.9 `crawl_config` shape

    crawl_config {
      seed_urls[]        1..20
      sitemap_urls[]     0..5
      allowed_domains[]  defaults to the hosts of seed_urls
      path_rules { allow[], deny[] }     -- deny wins
      max_pages          1..KNOWLEDGE_CRAWL_MAX_PAGES
      max_depth          0..5
      allowed_ports[]
      schedule_enabled   bool
      schedule_hours     24 | 168
    }

`respect_robots` is **not a field**: it is always true (§14.7).

Persistence of this shape (the column and its migration) and its validation
at a route land in **TASK-0016** (plan §8.1). TASK-0014 consumes only
`allowed_domains` and `allowed_ports`, as a frozen dataclass on the fetch
port; it stores nothing and validates no request body.

### 14.10 Settings

    KNOWLEDGE_CRAWL_USER_AGENT           non-empty (default "EnterpriseSupportAgent-Crawler/1.0")
    KNOWLEDGE_CRAWL_CONTACT              no default; REQUIRED to be non-empty before any
                                          fetch. The User-Agent is f"{ua} (+{contact})", so an
                                          absent contact fails FETCHER construction
                                          (`safe_http_fetcher_for(settings)`) and
                                          `crawl_user_agent()` — every path that could send a
                                          request — rather than sending an unattributed crawler
    KNOWLEDGE_CRAWL_MAX_REDIRECTS        default 5; must be 1..5
    KNOWLEDGE_CRAWL_MAX_BODY_BYTES       default 10_485_760; must be positive
    KNOWLEDGE_CRAWL_CONNECT_TIMEOUT_S    default 10; must be positive
    KNOWLEDGE_CRAWL_READ_TIMEOUT_S       default 20; must be positive
    KNOWLEDGE_CRAWL_SITEMAP_MAX_DEPTH    default 2; must be 1..2

Every one of these is fail-closed at `Settings` construction: a value outside
its stated range is refused, never clamped to the nearest legal one — a
clamped `KNOWLEDGE_CRAWL_MAX_REDIRECTS=50` would silently run a 5-hop policy
while its operator believed otherwise. Defaults live in `api/config.py`'s
docstring and `.env.example`, never as a literal at a call site, and the
drift test pins them. `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES` is **not**
re-declared here; §14.8 reads TASK-0012's.

*Amended 2026-08-29 (in-task, after the subtask .4 review): this section
first said an absent `KNOWLEDGE_CRAWL_CONTACT` "fails Settings
construction". It does not, and must not. `Settings` is constructed by the
API process on every request path, and that process never crawls; making the
field required at construction would make every `Settings()` call site — the
whole test suite included — raise for want of a variable irrelevant to what
it is doing. The requirement is enforced instead at the two places that
actually precede a request, `safe_http_fetcher_for(settings)` and
`crawl_user_agent()`, so it is still impossible to send an unattributed
crawler; only the moment of the refusal moved, from process start to fetcher
construction. `api/config.py`'s entry records the same deviation, and
`tests/api/test_knowledge_config_fields.py`'s docstring records the identical
precedent for `KNOWLEDGE_EMBEDDING_PROVIDER`. Every other knob in the table
above is still validated at `Settings` construction.*

A response body is read up to `KNOWLEDGE_CRAWL_MAX_BODY_BYTES` and the result
is marked truncated at the cap — a crawler that reads an unbounded body from
a host it does not control has no memory bound at all.

### 14.11 Proofs this amendment binds

The canonical form is proven by a table of input/output pairs covering all
eight rules in order, by the tracking deny list being asserted as a closed
frozen set rather than a pattern, by equivalent forms collapsing to one entry
under dedupe, and by userinfo being refused at canonicalisation rather than
stripped (unit). The address policy is proven by an adversarial table of ≥ 40
literals — every forbidden range, every `::ffff:`-mapped form, every
decimal/octal/hex/short IPv4 spelling and every zone-id IPv6 form — by a
mixed candidate set where one forbidden answer rejects the whole set, and by
every member of the closed reason vocabulary being exercised at least once
(unit). The fetch posture is proven by the injected-resolver/local-connector
success path running the production policy code (api), by the **real**
resolver refusing a host that resolves to loopback (api — the transport
failure injection), by the connection being opened to the approved IP while
`Host`/SNI/certificate verification keep the original hostname (api), by a
redirect hop re-running the whole policy (api), by a redirect outside
`allowed_domains` being refused (api), by the sixth redirect being refused
(api), by a userinfo URL being refused before any resolution happens (api),
by a port outside `allowed_ports` being refused (api), by a trailing-dot host
and its IDNA form reaching the identical policy decision (api), by ambient
proxy environment variables being ignored (api), and by a body over the cap
being capped and marked truncated (api). The Settings are proven by every
crawl knob failing closed outside its range and by the contact being required
for the User-Agent (unit). That there is exactly **one** egress point is
proven structurally: no module under `src/` opens an outbound socket outside
the connector adapter and its resolver (static). "No module" is the claim's
intent, not its literal reach, and the two standing exemptions are named here
rather than left to be rediscovered: `adapters/knowledge/
malware_scanner_clamd.py` dials an operator-configured infra socket
(TASK-0012 — a host from the compose environment, never from tenant input),
and `knowledge/ingestion_worker.py` calls `socket.gethostname()` only, to
label a job lease. Both are pinned narrowly: the worker's exemption is
asserted to remain `gethostname` alone, so a future
`socket.create_connection` there fails the proof. The forbidden import set is
`socket`, `ssl`, `httpx`, `requests`, `urllib3` and `http`, plus the calls
`open_connection`, `getaddrinfo` and `create_connection` however imported.
Stdlib `urllib.request` is covered too, as of review defect D2 (commit
`2ebd3b5`): it is matched by its **full dotted name** rather than by a
top-level one, because `urllib` as a top-level name cannot be forbidden —
`urllib.parse` is pure string work the canonicaliser legitimately uses. The
call names `urlopen` and `Request` are matched however they are imported, so
both `import urllib.request` and `from urllib.request import urlopen` are
caught; rogue fixtures for both spellings prove it. This closes the gap this
amendment recorded when §14.11 was first written, when the set held only the
third-party `urllib3` (static). robots and sitemap are proven by robots being
fetched with the fixed User-Agent, cached once per host per sync, a
disallowed path never being fetched, sitemap index recursion stopping at
depth two, a gzip sitemap over the decompression cap being refused, and
cross-domain sitemap entries being dropped (api). TASK-0014 renders nothing,
so the adversarial trio's role-variant journey and keyboard-path rows are
recorded `deferred` to TASK-0016's corpus-management UI — not skipped, and
never counted as proof.
## 17. Amendment (2026-08-29, TASK-0013): file product journey

*Plan mapping: `docs/phase2-remaining-plan.md` rev 2 §5 labels this
amendment "§11" by its own numbering; the contracts file's next-free-number
rule wins, and §14–§16 are reserved for TASK-0014/0015/0016, so this one is
**§17**. **No migration — TASK-0013 adds no columns and no tables; `0010`
stays head.** Nothing in §1–§13 is edited; every change below is additive.*

**Scope.** The file journey a person actually walks: upload a file, see
what the system made of it, read the text before and after it goes live,
download the original, and see what it costs. Backend adds exactly one
route (17.1). The rest is UI over surfaces §12 and §13 already froze, plus
one same-origin relay on the frontend (17.3) that adds no backend surface.

### 17.1 Version preview route

    GET /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources/{sid}/preview
        ?which=latest|active                                        viewer+

    200 -> {which: "latest"|"active", version: int, version_id: str,
            text: str, truncated: bool, char_count: int}

`text` is the chosen version's extracted text truncated to
`KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS`; `char_count` is the length of the
**full** stored text; `truncated` is `char_count > KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS`.
§6's "content is NOT echoed in lists; GET /sources/{sid} includes content
of latest_version only" stands — this route is that rule's narrow, capped
exception, and the only place the **active** version's text is readable.

| Case | Response |
|---|---|
| `which=active`, `active_version_id IS NULL` | 409 `conflict` — "This source has no active version yet." |
| `which=latest`, no version rows | 409 `conflict` — "This source has no versions yet." |
| `which` omitted, or any value but `latest`/`active` | 422 `validation_error`, loc `("query", "which")` |
| source/agent not in this workspace | 404 `not_found` |
| non-member | 404 `not_found`, byte-identical to an unknown workspace (I2) |
| no session | 401 `unauthenticated` |
| version's `scan_status = 'flagged'` | **200** — see below |
| file version still `content = ''` | **200** with `text: ""`, `char_count: 0` |

Two of those are deliberate non-refusals. **Flagged does not refuse
here:** §13.6 scopes its refusal to `GET .../versions/{vid}/download`
(raw bytes), and §13.5 leaves a flagged active version active and
serving; a preview is neither a byte download nor a deactivation. **An
unparsed file version is not an error:** `content = ''` is §12.3 step 5's
identity at upload time, so an empty preview is the truthful answer the
UI renders as "not parsed yet" — never a fallback to another version.

The route is a pure read: no audit event (like `retrieval-preview` and
the §12.7 storage routes), no `BlobStore` (INV-KNOW-0005 — the text comes
from `knowledge_source_versions.content`, never from the raw bytes), and
no repository Protocol method (it composes `get_source`,
`get_source_version` and `list_source_versions`).

**New Setting.** `KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS`, positive int,
default **2000**, and `<= KNOWLEDGE_MAX_CONTENT_CHARS` (Settings refuses
otherwise, fail-closed, the same shape as `KNOWLEDGE_PARSE_MAX_CHARS` in
§13.7). Per §12.8/§13.7 the default lives in `api/config.py`'s docstring
and `.env.example` and never as a literal at the call site;
`tests/api/test_config_defaults_drift.py` pins all three copies.

### 17.2 Latest vs active — the labelling rule

A source can hold two versions a reader cares about at once, and they are
not interchangeable. The UI labels them **"Latest (not yet live)"** and
**"Active (what the agent uses)"** and **never shows one as the other**.

`which=active` resolves from `knowledge_sources.active_version_id` alone
— never "the newest row whose `status` is `active`", and **with no
fallback to latest** when the pointer is unset. An absent pointer is
17.1's 409, not a substitution. This is EXP-0010's serving-pointer class:
a fallback here would render a staged draft under the label "what the
agent uses", which is precisely the lie this rule exists to forbid.

### 17.3 Same-origin download relay (frontend only)

The browser reaches §12.5's download through **`/api/knowledge/download`
on the frontend origin**, which forwards the session cookie and streams
the backend response with `Content-Type`, `Content-Length`,
`Content-Disposition` and `X-Content-Type-Options` relayed verbatim.

This exists because the session cookie is set on the frontend origin
(`frontend/src/app/api/session/route.ts`) and `API_BASE_URL` is a
different origin that is not even resolvable from the browser under
compose — a direct `<a href>` to the backend would arrive with no cookie.

The relay **changes no backend surface and adds no authorization
decision**: §12.5's route remains the single place where role, tenancy
and §13.6's flagged refusal are decided; the relay only carries the
credential and the bytes.

### 17.4 Storage surfaces get UI

§12.7's two summaries are unchanged on the wire and now rendered:

- **agent scope** (`GET .../knowledge/storage`, viewer+) as a storage bar
  on **Build › Data sources** — that is where files and quota refusals
  live; `agents/[agentId]/page.tsx` is a bare `redirect()` and renders
  nothing;
- **workspace scope** (`GET /api/v1/workspaces/{ws}/storage`, admin+) on a
  new page route **`/agents/{id}/settings/storage`**.

Being a new data-rendering `page.tsx`, the latter owes
`tests/invariants/test_page_routes_have_browser_coverage.py` a Playwright
`page.goto`, and INV-QA-0001 owes browser-level coverage to every surface
in 17.1–17.4 — including 17.1's route, which reaches the browser only
through the version-preview component.

Error text stays authored in the backend (TASK-0008:
`adapters/knowledge/errors.py::USER_MESSAGES` plus "Support code: <request
id>"); the UI renders `job.error` / `ApiError.message` verbatim and uses
`job.failure_kind` for tone and badge only.
