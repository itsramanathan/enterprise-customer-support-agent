# ADR 0038: Durable Job Execution & Worker Posture

- **Status**: Accepted
- **Date**: 2026-08-28
- **Deciders**: Phase 2 remaining-work planning (TASK-0010)
- **Component**: Knowledge Module (ingestion), Platform Runtime
- **Relates To**: [ADR 0003](0003-document-ingestion-sync-strategy.md), [ADR 0034](0034-platform-engineering-kubernetes-infrastructure.md), [ADR 0037](0037-pgvector-reference-retrieval-store-and-ingestion-port.md), `docs/specs/phase2-contracts.md` §11, `docs/phase2-remaining-plan.md` §2

---

## 1. Context & Problem Statement

ADR 0037 §2.4 bound slice 1's `KnowledgeIngestion` adapter as an inline
runner: the train pipeline executes inside the HTTP request after the job row
is committed as `queued`, with the actor, correlation id and the
failure-injection flag held only in process memory. The port's shape (202 +
poll) was chosen so that a worker-backed adapter would change no contract —
but no such adapter existed. A job therefore lived exactly as long as the
request that created it: an API restart or a crash between stages left a row
stuck `queued`/`running` forever, and `ingestion_jobs` had no attempt, lease,
owner, kind or requester columns with which recovery could even be expressed.

Every remaining Phase 2 capability multiplies that exposure — crawling a site
(TASK-0015) or parsing an upload in an isolated child process (TASK-0012)
cannot run inside a request — and the external review of the Phase 2 plan
was right that "durable ingestion jobs" cannot be claimed with an in-process
task. The reference deployment is docker compose (ADR 0034's Kubernetes
posture is Phase 7), Postgres is the only stateful service in the critical
path, and Redis exists but carries no durable state.

## 2. Decision

1. **The job row is the unit of durability.** `ingestion_jobs` gains kind,
   requester identity, correlation id, attempt/max_attempts, lease columns,
   supersession, failure kind, progress and the persisted failure-injection
   flag (contracts §11.1, migration `0008`). Everything the executor needs is
   in the row; nothing lives in the enqueuing process.
2. **Postgres is the queue.** A worker process claims with one
   `UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED LIMIT 1)` over the
   predicate `status = 'queued' OR (status = 'running' AND lease_expires_at <
   now())`, heartbeats to renew its lease, and guards every later write with
   `lease_owner = me AND status = 'running'`. Recovery of abandoned work is
   *only* the claim predicate's second branch; after `max_attempts` the job
   fails with a translated error and the serving pointer is untouched. No
   broker (Redis streams, RabbitMQ, Celery) is introduced: a partial unique
   index gives one open job per source, `SKIP LOCKED` gives at-most-one
   claimant per row, and the activation compare-and-set (ADR 0037, INV-KNOW-
   0002) gives exactly-once activation — the three properties a broker would
   otherwise have to be configured and proven to provide.
3. **One stage implementation, two hosts.** The pipeline stages are extracted
   into a single module; the worker and the inline runner both host it. Every
   stage is idempotent (staging upserts on the existing `(source_version_id,
   ordinal)` key; copy-chunks is keyed; activation is the unchanged CAS
   transaction that also marks the job succeeded and writes the audit event),
   so a re-claim after a crash converges to the same end state as a clean
   run. The single write site for `active_version_id` is preserved by
   construction.
4. **Enqueue-only edges.** The API's train route and the `sync_due` CLI (and
   the compose `scheduler` that runs it nightly) only insert queued rows. The
   inline runner remains as the development/test fast path behind
   `KNOWLEDGE_JOB_EXECUTION=inline`, which `Settings` refuses outside
   `development|test` at construction — the same fail-closed shape as
   `KNOWLEDGE_INGESTION_FAILURE_INJECTION`. Compose sets `worker` explicitly.
   The default is `inline` rather than `worker` so that the ~40 existing
   offline test sites keep constructing `Settings(...)` unchanged and a
   production deployment that forgets the variable refuses to start rather
   than silently executing in-request.
5. **Supersession, not conflict, for unclaimed work.** A new train while a
   job is `queued` supersedes it (terminal status `superseded`) in the same
   transaction; a train while a job is `running` stays 409. The 202 + poll
   contract and the UI are unchanged apart from treating `superseded` as
   terminal.

## 3. Consequences & Trade-offs

- **Positive**: a train survives an API restart; abandoned work is recovered
  without an operator; the reference deployment gains no new stateful
  service; every property is provable against the real Postgres in the
  existing `infra` marker, and the offline suite keeps its inline fast path.
- **Positive**: TASK-0011–0016 inherit a durable executor (blob reconciler,
  parse/rescan jobs, crawl snapshots, nightly sync) and only add job kinds.
- **Negative**: polling a table is less efficient than a push queue; at the
  reference deployment's volume (one worker, tens of jobs) this is
  irrelevant, and `KNOWLEDGE_WORKER_POLL_SECONDS` bounds the cost. Moving to
  `LISTEN/NOTIFY` or a broker is an adapter change behind the same claim
  function, recorded here as the seam.
- **Negative**: a heartbeat interval shorter than a GC pause or a very slow
  stage can lose a lease to a recovering worker; the guard on every
  post-claim write means the loser writes nothing, and the idempotent stages
  mean the winner's result is identical — the cost is duplicated work, never
  a divergent state. Defaults are chosen with the lease several multiples of
  the heartbeat, and `Settings` refuses the inverse.
- **Negative**: `superseded` is one more terminal status the frontend must
  know; it is additive and rendered as terminal, never as an endless poll.
- **Deferred**: cancellation (`cancel_requested_at` is reserved, no route
  sets it), per-kind concurrency limits, and the sync routes themselves
  (`source_sync`/`agent_sync`, TASK-0015/0016). A Kubernetes CronJob replaces
  the compose `scheduler` in Phase 7 (ADR 0034).
