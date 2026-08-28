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
