# Release notes — Phase 2: Knowledge sources & training pipeline (cumulative)

**Revision 4 (2026-08-29).** Cumulative record of everything Phase 2 has shipped, in the order it landed: slice 1 (TASK-0004, revision 1), the handoff defect batch (TASK-0006–0009, revision 2), durable job execution (TASK-0010, revision 3), file storage foundation (TASK-0011, revision 4). Earlier revisions of this file remain in git (`6aa9b52` rev 1, `953db66` rev 2) and in the artifact's version history.

**Branch:** `phase-2`, pushed at `85816dc` (210 commits ahead of `dev`, which stays the baseline at `ab5d8a0`; 0 the other way). Harness `check.py`: **0 blocking findings** at `85816dc`; all nine tasks (0001/0002/0004–0010) re-verdicted and re-gated at HEAD; TASK-0010 `complete`. Contract: `docs/specs/phase2-contracts.md` (+ amendments §2.1, §3.1, §11). Decisions: `ADR/0037`, `ADR/0038`. Plan for the rest: `docs/phase2-remaining-plan.md` rev 2.

---

## 0. Phase 2 at a glance

| Revision | What | Verification |
|---|---|---|
| 1 — slice 1 (TASK-0004) | Text & Q&A sources, immutable versions, sanitize-first, chunk/embed, stage, CAS activation, retrieval preview, roles, audit, paging; Data sources page | 979 pytest (30 infra) · mypy 217 · vitest 74 · 25/25 headed · 24/24 claims · check 0 at `152eb5d` |
| 2 — handoff defect batch (TASK-0006–0009) | P2-033/034 (critical), P2-037/038 remediated at root cause; clean-environment re-verification | 1043 pytest · mypy 229 · 28/28 headed · 8/8 gates · 40/40 claims (5 tasks) · check 0 at `74d4d39` |
| 3 — durable jobs (TASK-0010) | Postgres-leased worker, enqueue-only API/CLI, execution-mode gating, supersession, scheduler (enqueue half) | 1182 pytest (63 infra, worker running) · mypy 241 · vitest 83 · 31/31 headless + headed · 9/9 gates · 18/18 claims · check 0 at `85816dc` |
| 4 — file storage foundation (TASK-0011) | Blob ledger with row-locked reserved quota, streaming upload/download, reconciler job kind on its own queue, two storage scopes | 1263 pytest (84 infra, worker+scheduler+reconciler running) · mypy 254 · vitest 91 · 35/35 headless + 4/4 headed · gates/claims/check: see the ledger at the re-gate HEAD |
| Next — TASK-0012 → 0016 | Secure processing → file journey → URL kernel → URL snapshots & sync → corpus UI | Phase 3 starts only after all seven remaining-plan tasks are `complete` |

## 1. Slice 1 — the knowledge spine (TASK-0004, revision 1)

### Backend
| Area | Delivered | Where |
|---|---|---|
| Connection pool (prerequisite) | One lifespan-managed `asyncpg.Pool` replaces all 16 per-call `asyncpg.connect` sites (repository ×14, health, seed). Sizes from `DATABASE_POOL_MIN_SIZE`/`MAX_SIZE` (validated). | `api/main.py`, `api/repository.py`, `api/tenancy.py`, `api/config.py` |
| Session hardening (prerequisite) | Validly-signed cookie with non-UUID `user_id` → 401, was 500. Non-JSON payload pinned as already fail-closed. | `api/auth.py` |
| Schema | Migrations `0006` (`knowledge_sources`, `knowledge_source_versions` w/ immutability trigger + legal status transitions, `ingestion_jobs`) and `0007` (`knowledge_chunks`, `vector(64)`, HNSW cosine index). Both applied + downgrade/upgrade round-tripped on the compose stack. | `migrations/versions/0006_*`, `0007_*` |
| Domain & ports | `KnowledgeSource`, `SourceVersion`, `IngestionJob`, `ChunkProvenance`, `derive_source_status`; new `KnowledgeIngestion`, `EmbeddingProvider`, `ChunkingStrategy` ports (existing `KnowledgeEngine` port unchanged). | `domain/knowledge.py`, `ports/knowledge_ingestion.py` |
| Pipeline | Sanitize (PII → typed tokens) **before any persistence** → fixed-window chunking (800/100 chars, env) → deterministic offline embedding (sha256-seeded, 64 dims) → stage → **atomic activation** via compare-and-set on `active_version_id`. Hash-identical retrain copies the previous chunks instead of re-embedding. Failure-injection seam for tests (gated by settings **and** `ENVIRONMENT=development|test`). | `adapters/knowledge/*`, `api/repository.py` |
| HTTP surface (8 routes) | `GET/POST /knowledge/sources`, `GET/PUT/DELETE /knowledge/sources/{sid}`, `POST …/train` (202, pollable), `GET /knowledge/jobs/{id}`, `POST /knowledge/retrieval-preview`. Paging per Phase 1 §6.1; reject-never-clamp validation; audit event per mutation in the same transaction. | `api/routes/knowledge.py` |
| Roles | viewer: list/read/preview · editor+: create/edit/disable/train · non-member: 404 identical to nonexistent agent. | `phase2-contracts.md` §5 |
| Seed | `viewer@acme.com` (viewer role) added to the demo workspace for role-variant testing. | `api/seed.py`, `adapters/platform/identity.py` |

### Frontend
- **Build → Data sources** page (`/agents/[agentId]/build/data-sources`): list with status/active-version/error, add & edit text and Q&A sources, Train with job status, keyboard-operable disable confirmation, retrieval-preview panel with provenance. Role-aware controls. Typed `apiClient` methods + pure helpers with vitest coverage.

### Proven in a real browser
Train-and-preview · edit-then-preview-unchanged-until-retrain · failed-train-leaves-previous-serving · disable-removes-chunks (keyboard path) · role-variant (builder vs viewer) · cross-tenant not-found. Invariants: `INV-KNOW-0001` provenance, `INV-KNOW-0002` activation atomicity (critical), offline knowledge path, PII persistence boundary. Review catch → `EXP-0010` (hash short-circuit activated a chunkless version; fast path now copies chunks).

## 2. Handoff defect batch (TASK-0006–0009, revision 2)

Handoff verdict was NO-GO on P2-033/034 (critical) and P2-037/038. All four remediated at root cause; the full release-verification workflow re-run on a **clean environment** (`docker compose down -v` → rebuild → migrate → reseed → all eight tasks re-gated).

| ID | Title | Task | Root cause (one line) | Remediation | Status |
|---|---|---|---|---|---|
| **P2-033** | Browser environment configuration not reliably applied | TASK-0006 | Every process (gate.py, Playwright config, fixtures, the API in compose) re-derived the database from ambient state with its own precedence; nothing ever checked they agreed. Reproduced as a **reachable, schema-shaped, wrong instance** passing the whole suite green. | `/ready` exposes a non-secret **database instance identity** (`sha256(system_identifier:current_database)[:16]`, port/host-independent); the e2e preflight computes the same over its own connection and **refuses on mismatch**, printing which precedence level produced its DSN; gate.py hands the resolved DSN + identity to Playwright explicitly. Python/TS parity pinned. | Fixed, proven live |
| **P2-034** | DB and cache ports exposed on all interfaces | TASK-0007 | Docker's `0.0.0.0` default by omission; no test read `ports:`. | All four published ports bind `${*_BIND:-127.0.0.1}`; widening is an explicit per-service variable documented in `.env.example`; invariant fails any `ports:` entry without a loopback-defaulting host interface. | Fixed, proven live |
| **P2-037** | Internal configuration detail in user-facing failures | TASK-0008 | Runner persisted `str(exc)`; no translation table; exception never logged with a correlation id; `RequestIdLogFilter` existed but was never installed. | Closed translation table + `Support code: <request_id>`; `logger.exception` at the single catch; logging config installs the filter; static invariant refuses any `mark_job_failed` not routed through `translate()`. Contracts §2.1. (Revision 3 adds `lease_expired`, `unsupported_job_kind`.) | Fixed, proven live |
| **P2-038** | Data Sources lacks an applied styling layer | TASK-0009 | Semantic classnames written with no rule and nothing binding markup to the stylesheet — **12 files**. | Rules for every gap on the existing BEM/state-panel vocabulary; invariant fails any literal `className` with no `globals.css` rule (no allowlist); headed proof with computed-style assertions at 1280/390px. | Fixed, proven headed |

Guardrails honoured: no port special-cased; no startup failure suppressed; no isolation check weakened; no string-specific filtering; all states styled; product contracts unchanged except by dated amendment.

## 3. Durable job execution (TASK-0010, revision 3)

**Outcome.** A train enqueued from Build → Data sources completes to `succeeded` through a separate, Postgres-leased **worker** process — proven headed with `docker compose restart app` between the click and the worker's claim. The API and the CLI only enqueue; nothing executes in the API process when `KNOWLEDGE_JOB_EXECUTION=worker` (the compose default). The 202 + poll contract and the UI are unchanged apart from one additive terminal status, `superseded`.

**Contract.** `docs/specs/phase2-contracts.md` **§11** (dated amendment; the plan's table calls it "§8" — the frozen file already had §8–§10; every later amendment follows the same next-free-number rule) and **ADR 0038**. Migration **`0008_ingestion_jobs_durable`** (revised once in-task, before any gate): `ingestion_jobs` gains `kind`, `queue`, `requested_by`, `request_id`, `attempt`/`max_attempts`, `lease_owner`/`lease_expires_at`/`heartbeat_at`, `superseded_by`, `failure_kind`, `progress`, `cancel_requested_at`, `inject_failure`; status CHECK gains `superseded`; `source_version_id` nullable for sync kinds; partial unique index = one open job per source (queue-agnostic); `knowledge_sources.next_sync_at`/`schedule_enabled` (semantics owned by TASK-0015).

**What shipped.**
- One stage implementation (`adapters/knowledge/ingestion_pipeline.py`), two hosts: the thin inline runner (dev/test fast path; `Settings` refuses `inline` outside development|test at construction) and `knowledge/ingestion_worker.py` (claim with `FOR UPDATE SKIP LOCKED` on its configured queue, heartbeat, guarded post-claim writes, recovery only through the claim predicate, `max_attempts` → `failed`/`lease_expired`). Every stage idempotent; activation is the unchanged compare-and-set.
- Supersession: a second Train while a job is `queued` supersedes it (202); while `running` it stays 409.
- `knowledge/sync_due.py` (enqueue-only CLI) and the compose `scheduler` service (`knowledge/sync_scheduler.py`, fires at `KNOWLEDGE_SYNC_DUE_AT` UTC); scheduler-enqueued rows carry a seeded **system user** as `requested_by` (zero memberships; every workspace-scoped route 404s it). A `source_sync` row claimed before TASK-0015 fails `unsupported_job_kind`, audited as that actor.
- Frontend: the card refreshes the source when its job reaches a terminal state (root cause of three worker-mode browser failures — and of the previously "unexplained" visual-spec flake: the badge colour was read before the state it derives from had arrived); `superseded` renders as terminal.
- New env (all documented in `.env.example`, defaults in `api/config.py`, never at call sites): `KNOWLEDGE_JOB_EXECUTION`, `KNOWLEDGE_JOB_QUEUE`, `KNOWLEDGE_JOB_LEASE_SECONDS`, `KNOWLEDGE_JOB_HEARTBEAT_SECONDS`, `KNOWLEDGE_JOB_MAX_ATTEMPTS`, `KNOWLEDGE_WORKER_POLL_SECONDS`, `KNOWLEDGE_SYNC_DUE_AT`.
- Invariants: `INV-KNOW-0003` (stages idempotent, lease-guarded writes; covers `queue_consumers` — the discovery rule now sees a Postgres-table consumer), `INV-KNOW-0004` (enqueue-only edges; covers `scheduled_work`), `INV-KNOW-0002` generalised to one pipeline/two hosts. Lesson: `EXP-0012`.

**Verification at HEAD `85816dc`.** Backend **1182 pytest** (incl. 63 live-Postgres infra tests, run with the compose worker running) · mypy clean (241 files) · frontend lint/typecheck clean, 83 vitest · browser **31/31** headless via `INV-QA-0002`'s exact command and headed via the gate (28 existing + `knowledge-durable-jobs.spec.ts`: restart survival + role variant, transport failure through the worker, keyboard path + supersession), 0 leaked fixtures · risk YAML: 18/18 blocking claims proven at HEAD (`risk verify` exit 0; two `sync_due` claims re-proposed on classifier-clean proof files, old rows kept as accepted-risk bookkeeping) · nine verdicts (`reviewer-fable` ≠ every task's agent) and nine gates pass at HEAD · `check.py` **0 blocking, 9 warnings** (all open sanctioned limitations).

**Process record.** 22 implementation commits in nine Sonnet groups (a, b, b2, b3, c, d, e, f, g, h); every group RED→GREEN in separate commits, every RED re-run at its parent by the orchestrator (migration REDs via `alembic downgrade 0007`). Review defects caught by re-running rather than reading reports: literal limit defaults (`max_attempts=3`, `lease_seconds=60`, `queue="default"`) ×3 groups; a live worker consuming the infra suite's fixture jobs (→ `queue` column); scheduler rows with no audit actor burning attempts into `lease_expired` (→ system user); two mapped infra proofs a group reported as covered but never wrote (→ b3); the bare `npx playwright test` running specs in parallel around the API-restart spec (→ `workers: 1`, g); the amendment classifier refusing a proof file whose history contains a test-removal event (→ `test_sync_due_cli.py`, h). One implementer ran `docker compose down -v` unasked (dev volume rebuilt from `0001`; dev database identity changed again) — recorded, not repeated.

**Deferred (recorded in §11/ADR 0038).** Cancellation (`cancel_requested_at` reserved), per-kind concurrency, the sync routes themselves (TASK-0015/0016), K8s CronJob (Phase 7), a broker/`LISTEN/NOTIFY` behind the same claim function.

## 4. File storage foundation (TASK-0011, revision 4)

**Outcome.** An editor uploads a file as a knowledge source (or a new version of one) through a multipart request that is **streamed** to a blob store while it is counted and hashed — never buffered whole — and refused mid-stream past the declared size or `KNOWLEDGE_UPLOAD_MAX_BYTES`, or before any byte is read when the workspace's reserved-plus-used bytes would exceed its quota (checked under a row lock, so two concurrent uploads cannot both pass). The source lists with a `file` block (name, MIME, size, scan status, blob state); an editor downloads the identical bytes as an attachment (RFC 5987 filename, `nosniff`); a viewer or non-member cannot. A viewer sees the agent's stored-file bytes and version count; an admin sees the workspace total with a per-agent breakdown. A crash between the stream and the finalize leaves the ledger row `reserved|written`, and a **reconciler** job — a `blob_reconcile` kind claimed by a worker on its own queue (compose service `reconciler`), enqueued every `KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS` by the scheduler or on demand by a CLI — releases stale reservations and marks finalized rows whose object is missing `orphaned`. Raw bytes never enter Postgres; every DB row derived from content is sanitized first. The upload UI is TASK-0013; training a file source is refused 409 until TASK-0012 lands parsing.

**Contract.** `docs/specs/phase2-contracts.md` **§12** (dated amendment; the plan's "§9") and **ADR 0039** (the plan's SSRF ADR shifts to 0040). Migration **`0009_knowledge_files_and_blobs`**: `source_type` gains `file`; version file columns (`file_name`, `mime_type`, `byte_size`, `blob_id`, `blob_sha256`, `scan_status`, `scan_engine` — the first five folded into the 0006 immutability trigger, the scan pair deliberately mutable for TASK-0012's rescan); `knowledge_blobs` (lifecycle `reserved → written → finalized`, `reserved|written → deleted`, `finalized → orphaned`); `workspace_storage` (the single row-locked quota counter); `ingestion_jobs.kind` gains `blob_reconcile` with `source_id` nullable for that kind and a partial unique index on `(kind, queue)`. Three in-task revisions, all before any gate: §12.8's `!= KNOWLEDGE_JOB_QUEUE` rule withdrawn (unsatisfiable for the reconciler process itself); §12.4's reconcile audit written **per touched workspace** through a new lease-guarded `mark_job_succeeded` (`audit_events.workspace_id` is NOT NULL); §12.1's reconcile index scoped per queue (the live scheduler's row collided with per-test queues — EXP-0012's class). `0009` was edited in place for the last one exactly as `0008` was in TASK-0010 (downgrade → edit → upgrade, MANIFEST re-pinned).

**What shipped.**
- `ports/blob_store.py` (streaming only — no `-> bytes` API) and `adapters/knowledge/blob_store_local.py` (root `0700`, files `0600`, opaque UUID-derived keys, `O_NOFOLLOW|O_CLOEXEC` + realpath containment on every open, symlinked root refused, atomic rename, idempotent delete, partial object removed on write error).
- Repository: `reserve_blob` (workspace row `FOR UPDATE`, quota check, reservation), `mark_blob_written`, `release_blob` (audits `knowledge_source.upload_refused` with only `{reason_kind, byte_size, mime_declared}`), `finalize_file_source`/`finalize_file_version` (one transaction around the rename callback; version row with `content = ''` until TASK-0012 feeds finalize), `begin_download` (`FOR SHARE` + `knowledge_source.download` audit), storage summaries, reconciler row helpers, `mark_job_succeeded`; `claim_next_job` `LEFT JOIN`s sources so a source-less reconcile row is claimable; `mark_job_failed` fails closed on a NULL-source row instead of asserting.
- Routes: `POST …/knowledge/sources/upload`, `PUT …/sources/{sid}/upload` (multipart parser driven from `request.stream()` — never `request.form()`/`UploadFile`; `411` without `Content-Length`, `413` pre-read and mid-stream, `409 storage_quota_exceeded`), `GET …/versions/{vid}/download` (finalized only; `409 blob_not_available` otherwise), `GET …/knowledge/storage` (viewer+), `GET /api/v1/workspaces/{ws}/storage` (admin+, `by_agent` limited to readable agents); train on a file source `409`. Filename policy in `adapters/knowledge/filenames.py` (NFC, controls and directories stripped, capped by `KNOWLEDGE_FILENAME_MAX_CHARS`, then the PII scrubber) and one `Content-Disposition` builder. `python-multipart` joined `[project.dependencies]`.
- Reconciler: `adapters/knowledge/blob_reconciler.py` stages (per-row transactional, idempotent, explicit `now`), dispatched by `ingestion_pipeline.run_claimed_job` on kind; `knowledge/blob_reconcile.py` enqueue-only CLI; `sync_scheduler.py` runs the nightly sync-due and the reconcile interval as two timers; compose `reconciler` service and `blobs` volume.
- Frontend: `Source.file` type and a pure `describeFileSource` display helper (vitest) — no UI.
- New env (documented in `.env.example`, defaults in `api/config.py`, never at call sites): `KNOWLEDGE_BLOB_ROOT`, `KNOWLEDGE_UPLOAD_MAX_BYTES`, `KNOWLEDGE_STORAGE_QUOTA_BYTES`, `KNOWLEDGE_FILENAME_MAX_CHARS`, `KNOWLEDGE_BLOB_RECONCILE_QUEUE`, `KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS`, `KNOWLEDGE_BLOB_ORPHAN_AGE_SECONDS`.
- Invariants: new **`INV-KNOW-0005`** (raw-bytes boundary: no `-> bytes` on the port or its adapters, `open_read` pinned to the download route, no bytes-typed insert parameter); `INV-KNOW-0003` extended (`mark_job_succeeded` lease-guarded; reconciler per-row writes re-check state); `INV-KNOW-0004` extended (`blob_reconcile.py` enqueue-only; compose `reconciler` gated); PII boundary extended (`file_name` flows through `normalise_filename`); persistent-entities discovery sees `knowledge_blobs`/`workspace_storage`. Lesson: **`EXP-0013`**.

**Two suite-wide latent defects fixed at the class (not TASK-0011 code).** (1) Eleven route-test files issued session cookies at a pinned `NOW = 2026-08-22` while `require_session` verified against the wall clock; the 7-day TTL expired at 2026-08-29T00:00Z mid-task and 45 tests went red — first misread by the orchestrator as the group's regression. Fix: one injectable app clock (`create_app(now=)` → `app.state.now`, read by session verification), tests pin both sides to it, plus a regression test that advances the clock past the TTL. (2) Reconciler fixtures backdated `created_at`, so the live compose reconciler swept them mid-test; fix: `run_blob_reconcile`/`list_stale_unfinalized_blobs`/`run_once` take an explicit `now`, fixtures stay fresh and advance the clock (`grep backdate tests/api` is empty).

**Verification at HEAD (before the re-gate; the ledger's gate blocks are authoritative).** Backend **1263 pytest** (incl. 84 live-Postgres infra tests, run with the compose worker, scheduler and reconciler running) · mypy clean (254 files) · frontend lint/typecheck clean, **91 vitest** · browser **35/35** headless via `INV-QA-0002`'s exact command and **4/4** headed for `knowledge-files.spec.ts` (API-driven: upload → list with file block → byte-identical download with attachment/RFC 5987/nosniff; 413 before the body is read via a raw socket that never sends a body; viewer 403 and cross-workspace download 404 byte-identical to a nonexistent agent's; both storage scopes) · live compose: rebuilt image, real multipart upload → download, CLI-enqueued reconcile job claimed and succeeded by the `reconciler` service while the train worker logged no claim.

**Process record.** Six Sonnet groups (a–d, e+f), 41 implementation commits, every RED re-run at its parent by the orchestrator — in a scratchpad git worktree with `PYTHONPATH=<worktree>/src` after the first attempt without it reported false greens (the editable install resolves the main checkout). Review defects: an implementer's "1142 passed" was two filtered runs and hid a failing invariant; the orchestrator's own verification raced the implementer's dirty tree and produced moving "flakes"; both recorded in `EXP-0013` and the task's group notes. One implementer deleted terminal test job rows and two leaked fixtures from the shared dev DB to let a review downgrade run (dev artefacts only).

**Deferred (recorded in §12/ADR 0039).** Hard delete of blobs/versions; MIME/magic policy and malware scanning (TASK-0012); chunked uploads (`Content-Length` is mandatory — 411); per-agent quotas; S3-compatible adapter (Phase 7 config change behind the same port); backups/encryption-at-rest are the deployment's responsibility.

## 5. Remaining Phase 2 work (plan rev 2 §1)

| Task | Outcome demonstrable at the end | Amendment · migration |
|---|---|---|
| **TASK-0012** (next) | MIME/magic policy, malware adapter, isolated parser subprocess with limits, translated failures, poisoned-content boundary. | §13 · `0010_knowledge_scan_metadata` |
| TASK-0013 | Upload → train → latest-vs-active preview → storage UI, headed, accessible. | — |
| TASK-0014 | Canonicaliser, resolver, pinned-connection fetcher, redirect policy, robots/sitemap limits — injected resolver/connector, no bypass. | §14 · — |
| TASK-0015 | Page identity / versions / crawl snapshots with differential reuse; manual + agent-wide sync; due-source enqueue on the worker. | §15 · `0011_knowledge_pages` |
| TASK-0016 | URL CRUD, search/filter, latest-vs-active preview, bulk train, re-enable, per-page failures. | §16 · — |

Deferred beyond Phase 2, unchanged since revision 1: reranking/freshness/Bayesian authority (Phase 3); real embedding providers (DEC-04 — a Phase 3 entry blocker); train→admin escalation; Notion/ticket imports.

## 6. Known limitations (open, registered in `.harness/sanctioned-exceptions.yaml`)
| ID | Item | Disposition |
|---|---|---|
| `LIM-knowledge-cross-tenant-reverse-leg` | No workspace-B member is seeded, so the B-member→A-sources leg is API-proven, not browser-proven. | accepted, review by 2026-11-30 |
| `LIM-e2e-builder-journey-flake-2026-08-28` | One unexplained 322 ms pre-assertion failure of the builder journey during a revision-2 gate run. Revision 3 found and fixed the same read-before-state shape in the visual spec and made the suite serial; the original diagnostic is still lost, so the entry stays open until its review date. | accepted, review by 2026-11-30 |

By design, unchanged since revision 1: deterministic embeddings give meaningless scores (D4); Q&A bounds are contract literals (D5); failure-injection flag armed only in the dev compose stack and refused by `Settings` outside dev/test (D6); job status stored, not derived (D7). Revision 1's D1 (unstyled page) and D2 (raw error text) became P2-038/P2-037 and are closed.

## 7. Harness fixes landed along the way
- **Fix 16 U1** — analysis-before-change records; U2–U10 parked, run as a separate batch between product tasks.
- **Fix 17** — `complete` entailment-checked like `verified` (+ reconciliation block required). Found because a script promoted TASK-0007 to `complete` over a failed gate.
- **Fix 18** — browser failure artifacts preserved under `.harness/evidence/`; evidence truncation keeps head **and** tail; `reconcile` refuses on a malformed field. Found because TASK-0006's reconciliation had silently never been written.
- Discovery rule extension (rev 3): `queue_consumers` detects a Postgres-table consumer (`FOR UPDATE SKIP LOCKED`).
- Lessons: `EXP-0010`, `EXP-0011`, `EXP-0012`.

## 8. Process record (cross-revision)
- Slice 1: every group RED→GREEN except `9f4bca3` (repository methods as one GREEN; behaviour proven afterwards by live-DB tests); pool sizes as literals → Settings; chunkless activation → `EXP-0010`; amendment §3.1.
- Defect batch: `errors.py` inside TASK-0008's RED; fix 17 subjects mislabelled `fix16-U1`; stray `.zshrc` removed from the repo root on owner instruction.
- Durable jobs: see §3. Six untracked `docs/transcripts/*` files from other sessions are excluded locally (`.git/info/exclude`), not committed — owner's decision.

## 9. Operating notes
- Compose services: `postgres`, `redis`, `migrate`, `app`, `worker`, `scheduler`, `reconciler`, `frontend`; all published ports bind loopback by default. Blobs live in the `blobs` volume at `/var/blobs` (`KNOWLEDGE_BLOB_ROOT`).
- Migrations apply only via the compose `migrate` service; the DB is at `0009`. Reapply schema with that service's downgrade/upgrade — never `docker compose down -v`.
- `KNOWLEDGE_JOB_EXECUTION`: compose sets `worker`; `Settings` defaults to `inline` and refuses it outside development|test. e2e runs serially by config.
- Dev database identity changed at the revision-2 clean rebuild and again at the revision-3 unasked `down -v`; nothing pins the old values.
- Screenshots live in session scratchpads (ephemeral); ask to have them copied into the repo.
- Next session: TASK-0012 (secure file processing) — write its launch prompt from `docs/phase2-remaining-plan.md` §4 following `docs/phase2-task-0011-launch-prompt.md`'s shape.
