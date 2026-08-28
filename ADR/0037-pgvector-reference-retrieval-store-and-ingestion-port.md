# ADR 0037: pgvector as the Reference Retrieval Store & a Separate Knowledge Ingestion Port

- **Status**: Accepted
- **Date**: 2026-08-27
- **Deciders**: Phase 2 planning (TASK-0004)
- **Component**: Knowledge Module
- **Relates To**: [ADR 0002](0002-retrieval-engine-managed-rag-platform.md), [ADR 0003](0003-document-ingestion-sync-strategy.md), [ADR 0004](0004-extensible-chunking-and-embedding-abstractions.md), `src/enterprise_support_agent/ports/knowledge_engine.py`, `docs/specs/phase2-contracts.md`

---

## 1. Context & Problem Statement

ADR 0002 selected a *managed RAG platform* as the retrieval engine. DEC-03 in
`.harness/kickoff.yaml` later resolved the reference deployment stack to
self-hosted Postgres, and migration `0001` already enables the `pgvector`
extension. The two decisions have coexisted unreconciled: the ADR says
"managed platform", the running system has a vector-capable Postgres and no
managed platform. Phase 2 slice 1 (TASK-0004) is the first code that must pick
one.

Separately, the existing `KnowledgeEngine` port exposes only read-side and
batch verbs (`retrieve_candidates`, `select_context`, `run_nightly_batch_sync`,
`publish_conflict_event`). Ingestion — create a version, sanitize, chunk,
embed, stage, activate — has no port. This is the same contract-gap shape the
memory-state boundary documented for `IMemoryStateStore`.

## 2. Decision

1. **pgvector is the reference retrieval store.** Chunks and embeddings live in
   `knowledge_chunks` (migration `0007`) with tenancy provenance columns
   (`workspace_id`, `agent_id`, `source_id`, `source_version_id`) and a vector
   column sized by `EMBEDDING_DIMENSIONS` (env). Retrieval isolation is
   expressed in the SQL shape (join on the source's `active_version_id`,
   filter on workspace/agent/`disabled_at IS NULL`), not in a post-filter.
2. **Managed platforms remain adapter options, not the default.** ADR 0002's
   cost/variance/compliance analysis still holds for enterprises that already
   run such a platform; it is realised as an alternative adapter behind the
   same port, selected by configuration. ADR 0002 is not edited — this ADR
   supersedes its *default* while preserving its *option*.
3. **Ingestion gets its own port, `KnowledgeIngestion`**, plus the ADR 0004
   strategy ports made concrete (`ChunkingStrategy`, `EmbeddingProvider`).
   `KnowledgeEngine` is not mutated: mixing write-side lifecycle verbs into a
   read-side port would couple the conversation runtime (a future
   `KnowledgeEngine` consumer) to ingestion concerns it must never call.
4. **Slice 1 binds an inline runner and a deterministic embedding provider.**
   The runner executes the job synchronously inside the request after the job
   row is committed; the API shape (202 + poll) is already asynchronous, so a
   worker-backed adapter later changes no contract. The deterministic provider
   (content-hash-seeded, fixed dimension) proves provenance, tenancy, and
   activation offline; it makes no retrieval-quality claim. DEC-04 (real
   embedding model) stays open; when resolved, the model id is read through
   `api/config.py`, never a literal in source.

## 3. Consequences & Trade-offs

- **Positive**: one datastore for tenancy, audit, and vectors, so activation
  is a single transaction with a compare-and-set — the atomicity property the
  slice's DoD depends on. Fully offline gates.
- **Positive**: ADR 0003's rules 2–4 (hash-differential, tombstone, manual
  trigger) ship now; rule 1 (nightly window) is deferred to a later slice
  without changing any port.
- **Negative**: pgvector's ANN quality/scale ceiling is lower than a managed
  platform's; index choice (ivfflat vs hnsw) is recorded in migration `0007`
  and may need revisiting at volume. This is accepted for the reference
  deployment; the adapter seam is the mitigation.
- **Negative**: two ports touch the same tables (`KnowledgeEngine` reads what
  `KnowledgeIngestion` writes). The shared contract is the schema in
  `phase2-contracts.md` §1, and the activation invariant tests are what keep
  the two honest.
- **Deferred**: reranking, freshness, Bayesian authority (ADR 0001) remain
  unimplemented until a runtime consumes retrieval (Phase 3).
