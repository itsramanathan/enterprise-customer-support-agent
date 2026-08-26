# Phase 2 plan — Knowledge sources and training pipeline (slice 1)

Planned 2026-08-26 against HEAD `6830694` (branch `dev`). Plan only — no source
file changed. Planning artifacts created: `.harness/tasks/TASK-0003.yaml`
(tombstone), `.harness/tasks/TASK-0004.yaml`, `.harness/tasks/TASK-0004.risk.yaml`.
kickoff.yaml was deliberately NOT touched (phase 2 is already `next` there).

---

## 1. The TASK-0003 reconciliation — superseded, and why

`.harness/tasks/TASK-0003.risk.yaml` targets **Memory & State** (ADR 0006–0009,
the old blueprint roadmap's "phase 2"), while kickoff.yaml's Phase 2 is
**Knowledge sources and training pipeline**. The reconciliation is **supersede:
TASK-0003 is consumed; the real Phase 2 task is TASK-0004.** This is not a
naming preference — it is forced by the test suite:

- `tests/harness/test_risk.py:689` (`test_task_0003_risk_yaml_lints_clean`) and
  `:697` (`test_task_0003_risk_yaml_verify_fails_on_unproven_blocking_claim`)
  pin the on-disk `TASK-0003.risk.yaml` as a **permanent worked example whose
  risk.py `verify` must FAIL** (honest not-yet-implemented state, `proof: null`
  on blocking claims).
- A *real* task's gates require risk.py `verify` to eventually **PASS** at HEAD.
  Both cannot hold at one HEAD. Making TASK-0003 real would force editing a
  harness test exactly when gates must go green — the record-tampering class the
  rebuilt harness exists to prevent.
- SCHEMA.yaml: task ids are "assigned once … never reused."

Actions taken: `TASK-0003.yaml` written as a schema-conformant tombstone
(`status: abandoned`, `risk: TASK-0003.risk.yaml`, explanatory comments); a
header note added to `TASK-0003.risk.yaml` pointing at the tombstone and
TASK-0004 (comment-only — does not affect the pinned tests, which parse YAML
semantics). The Memory & State surfaces it frames remain valid pre-authored
property framing for the future Memory & State work (product Phase 3+), and a
future task may copy them forward under its own id.

---

## 2. Defensible scope — slice 1 of Phase 2

Phase 2 per `product_build_memory.md` §6 + ADRs 0001–0005 spans: source CRUD
(file/text/URL/Q&A), secure uploads + malware hook, SSRF-guarded crawling,
durable ingestion jobs, chunking/embedding strategy abstractions, pgvector
indexing, atomic activation, PII scrubbing, retrieval + native reranking,
freshness scoring, Bayesian source-authority conflict resolution. Far too much
for one provable task.

### TASK-0004 — "Text & Q&A sources: versioned ingestion, atomic activation, retrieval preview"

**In scope**
- `KnowledgeSource` CRUD for **text and Q&A sources only** (create, edit, list,
  disable/tombstone), workspace+agent scoped, role-gated, audited.
- `SourceVersion` records with server-computed `content_sha256` (ADR 0003's
  differential-indexing rule) — an edit creates a new version, never mutates one.
- **Sanitize-before-persist**: PII scrubbing runs before any source-version
  content, chunk, or embedding row is written. The persistence boundary IS the
  sanitize boundary (closes the Phase-1 defect class on this new surface by
  construction).
- Durable **ingestion job** rows (queued → running → succeeded|failed) executed
  **in-process** (injectable inline runner; no worker, no queue, no Redis
  dependency): parse → sanitize → chunk → embed → stage → **activate**.
- Chunking behind the existing `ChunkingStrategy` port (fixed-window baseline,
  ADR 0004); embedding behind the embedding-provider port with a
  **deterministic offline baseline provider** selected via env (DEC-04 is open;
  no hardcoded model IDs; reversible local default per §10).
- pgvector index (migration 0001 already enables the extension) with chunk
  provenance columns: `workspace_id`, `agent_id`, `source_id`,
  `source_version_id`.
- **Atomic activation**: staged chunks become retrievable only when a single
  transaction flips the source's `active_version_id` (compare-and-set on the
  job's version). A failed job leaves the previous active version serving.
- **Retrieval preview** endpoint + UI panel: query → active chunks with source
  provenance, strictly workspace/agent-scoped.
- Sources UI: list with type/status/timestamps, add/edit text & Q&A, train
  button, job progress, per-source error display, active-version indicator,
  disable with confirmation.
- Connection-pool prerequisite folded into the first commits (see §4).

**Deferred, and why**
| Deferred | To | Why |
|---|---|---|
| File uploads (type/size limits, malware hook) | Phase 2 slice 2 | Heaviest defect surface (parsing untrusted binaries); orthogonal to the pipeline spine; text/Q&A proves the spine first. |
| URL fetch/crawl (SSRF, canonicalization, limits) | Phase 2 slice 3 | External non-deterministic I/O — collides with hermetic gates until a fake-transport seam exists; SSRF deserves its own risk YAML. |
| Nightly 02:00 UTC scheduler (ADR 0003 rule 1) | Phase 2 slice 3 / Phase 7 ops | Slice 1 ships ADR 0003's rule 4 (manual trigger) first; a cron has no browser-verifiable outcome of its own and strains proof liveness. |
| Bayesian authority, reranking, freshness (ADR 0001/0002 online selection) | Phase 3 | No conversation runtime consumes retrieval yet; ranking quality is unverifiable without it. Preview returns raw similarity order + provenance. |
| Notion / ticket OAuth imports | Post-MVP | Product plan already defers them. |
| Real embedding providers | When DEC-04 resolves | Env-selected provider port makes this a config change, not a redesign. |
| Malware-scan hook, storage-usage UI, bulk selection | Slice 2 | Depend on file uploads. |

### Definition of done — three sharp claims (+ one boundary claim), Phase-1 style

Browser (Playwright, headed, real service), backed by API-level proofs:
1. **Training is real and observable**: a builder adds a text source, hits
   Train, watches the job reach `succeeded`, and the sources list shows exactly
   which source versions are active; retrieval preview then returns chunks
   citing that source.
2. **Activation is atomic**: editing a source changes retrieval-preview results
   **only after** successful re-activation; a version whose ingestion fails
   leaves the previous version's answers serving unchanged; a disabled source's
   chunks stop being returned.
3. **Tenancy holds**: a member of workspace B requesting workspace A's sources,
   jobs, or retrieval preview gets the not-found surface; retrieval never
   returns another workspace's chunks (API-proven, not just UI-proven).
4. **PII boundary**: seeded PII patterns in submitted content are absent from
   every persisted source-version, chunk, and embedding row (API/DB-level
   proof — the UI cannot see this, so e2e cannot prove it).

### Frozen contracts for the slice (phase1-contracts pattern)

To be expanded into `docs/specs/phase2-contracts.md` and frozen before
implementation, mirroring `docs/specs/phase1-contracts.md`:
- **Routes** (all under `/api/v1/workspaces/{ws}/agents/{aid}`):
  `POST|GET /knowledge/sources`, `GET|PUT|DELETE /knowledge/sources/{sid}`,
  `POST /knowledge/sources/{sid}/train`, `GET /knowledge/jobs/{job_id}`,
  `POST /knowledge/retrieval-preview`.
- **Tables** (new Alembic revisions 0006+; 0001–0005 immutable per INV-DB-0001):
  `knowledge_sources` (+ `active_version_id`, `disabled_at`),
  `knowledge_source_versions` (`content_sha256`, sanitized content),
  `ingestion_jobs`, `knowledge_chunks` (pgvector column + provenance).
- **Port decision (stated, not silent)**: the existing `KnowledgeEngine` port
  (`retrieve_candidates`/`select_context`/`run_nightly_batch_sync`/
  `publish_conflict_event`) has **no ingestion or source-CRUD methods** — the
  same contract-gap shape CLAUDE.md documents for `IMemoryStateStore`. Slice 1
  adds a separate `KnowledgeIngestion` port rather than mutating the existing
  port; recorded as a task-ledger decision + short ADR.
- **ADR divergence (recorded, ADRs not edited)**: ADR 0002 chose a *managed RAG
  platform*; DEC-03 resolved the reference stack to self-hosted
  Postgres+pgvector (migration 0001). Slice 1 implements pgvector behind the
  port; a new ADR should record pgvector-as-reference-deployment with managed
  platforms as an adapter option. ADR 0003's nightly window is deferred, its
  hash-differential + tombstone + manual-trigger rules ship now.

---

## 3. Risk YAML — authored now, before implementation

`.harness/tasks/TASK-0004.risk.yaml` is written with `property_framing` authored
by this planning session (`phase2-planner (fable, session bd92c503)`,
2026-08-26), `implementation_started_at: null`, `production_impacting: true`.
Three surfaces: `knowledge-source-write`, `ingestion-train-activate`,
`knowledge-retrieval-preview`. Verified: `risk.py lint` passes; `risk.py verify`
fails with "no proof" on every blocking claim — the honest pre-implementation
state (identical posture to the pinned worked example; do NOT launder claims
into accepted-risk to quiet it).

**Binding duty for the implementer**: stamp
`property_framing.implementation_started_at` on each surface when its code
starts. risk.py verify's ordering check (`authored_at <=
implementation_started_at`) silently depends on this being done honestly.

---

## 4. Prerequisites from the open product defects

The full 28-defect register is **not on disk in this repo** (searched docs/,
.harness/, git log) — I triaged the seven the team lead enumerated and can
extend if given a pointer to the register.

**Prerequisite zero (live blocker, owned by the harness units, not TASK-0004):**
at HEAD the harness suite is red — `tests/harness/test_check.py::
test_check_against_real_repo_produces_no_findings_beyond_sanctioned_exceptions`
fails with `gate.unprovenanced_pass` on all six TASK-0001/0002 gates. TASK-0004's
developer_loop runs the whole suite and inherits this. No Phase 2 gate evidence
until the baseline is green.

| Defect | Verdict | Why |
|---|---|---|
| 13 direct `asyncpg.connect` calls, no pool | **Prerequisite — folded into TASK-0004's first commits** | Ingestion is I/O-heavy and multiplies connection churn; atomic activation needs a transaction that spans multiple statements, which per-call connections structurally discourage (this exact architecture generated Phase 1's publish TOCTOU). A standalone pooling task can't exist under the gate set (see §6), so it rides in-slice: lifespan-managed `asyncpg` pool, repository methods take the pool. |
| Runtime state leaking across requests | **Prerequisite — fix before job endpoints land** | Job-status polling is per-request correctness; leaked state would make training progress lie, which is DoD claim 1. |
| `verify_session` raising on malformed `user_id` | **Prerequisite (cheap, first commit)** | Fail-closed 401, not a 500; every new knowledge route sits behind it. |
| Sanitized input not the persistence boundary | **Prerequisite by construction on the new surface** | Slice 1's pipeline makes sanitize-before-persist structural (DoD claim 4). The Phase-1 instance is repaired opportunistically in the same commit series, same invariant. |
| Postgres/Redis published without loopback binding | **Do now as one-line compose hygiene** (inside slice, not a gate) | Cheap; dev-compose only. Full network posture stays Phase 7. |
| Staging's credential-ignoring seeded identity provider | **Defer to Phase 7 / any shared-staging deploy** | Phase-1 contract already mandates refuse-to-start in production with the seeded stub; Phase 2 is local-first. Must be closed before any internet-reachable staging. |
| No README | **Defer to Developer Preview cut (end of Phase 3)** | Real, but not a Phase 2 gate; the preview release (Phases 0–3) is when self-hosters arrive. |

---

## 5. Universal invariants — stressed, and new

**Stressed (existing seven, route-enumerated — new knowledge routes are picked
up automatically):**
- `test_route_authz` + `test_route_indistinguishability` — 8 new routes; denial
  must be 404-indistinguishable cross-tenant, 403 for in-workspace role denial.
- `test_mutating_routes_audited` — source create/edit/disable/train must emit
  audit events.
- `test_mutating_routes_typed_body` — new POST/PUT bodies.
- `test_read_then_write_atomicity` — the activation flip is the sharpest
  instance yet.
- `test_page_routes_have_browser_coverage` (+ INV-QA-0002 execution half) — the
  new sources page needs a navigating spec.
- `test_session_token_path` — unchanged, but every new route sits behind it.

**Gap the seven cannot cover — their enumeration basis is HTTP routes.
Ingestion jobs are not routes**, so job state transitions, activation atomicity,
and the PII boundary escape universal enumeration entirely. Proposed NEW
invariants (authored as `maturity: draft`, with preconditions / expires_when /
risk_tags / proof_kind / quantification per `.harness/learned/README.md`;
per-instance proofs labeled honestly per the INV-SEC-0001 lesson):
1. **INV-KNOW-0001 (PII persistence boundary)** — no knowledge-path persistence
   write (source version, chunk, embedding) stores unsanitized content.
   Universal ambition: enumerate INSERT/UPDATE sites in the knowledge adapter;
   first proof will honestly be `per-instance`, `kind: api`/`infra`.
2. **INV-KNOW-0002 (activation atomicity)** — retrieval only ever serves chunks
   whose `source_version_id` equals the source's `active_version_id`, under
   concurrent train/disable. `kind: interleaving`/`infra` (real compose
   Postgres).
3. **INV-NET-0001 (offline-first knowledge path)** — static/universal: no
   module under the knowledge ingestion path imports or opens a network
   transport except behind the provider port (enforceable like INV-DB-0001's
   static scan). This is what keeps slices 2–3 from silently breaking hermetic
   tests, and it covers "external I/O" before any external I/O exists.
- Payload/upload-limit invariants are deferred with file upload (slice 2).

---

## 6. Where Phase 2 strains the harness — said now, not mid-phase

1. **Pure-infrastructure work cannot stand alone as a task.** All three gates
   are required and browser_qa `skipped` can never satisfy the entailment rule,
   so a pooling-only or compose-only task has no legal path to `verified`. That
   is why §4 folds the pool into TASK-0004. If Phase 2+ keeps generating infra
   work, the harness needs an explicit non-browser task shape — flagging, not
   proposing, here.
2. **Proof liveness vs long-running jobs.** Slice 1 dodges this deliberately
   (in-process, deterministic, injectable inline runner — a *planned* seam, so
   browser QA's progress-polling cannot flake). Slices 2–3 (crawler, scheduler)
   will NOT fit: a nightly cron has no test that "collects ≥1 and passes at
   HEAD" in any meaningful way, and crawl proofs need a fake transport. Budget
   harness design time before slice 3, not during.
3. **Hermetic execution vs pgvector.** Similarity-query and interleaving proofs
   need real compose Postgres (`infra` marker per RISK-SCHEMA; risk.py rejects
   fake-backed infra claims). Gate choreography: compose up → last non-ledger
   commit → quiet tree → developer_loop + risk verify + browser_qa in one
   sitting. Evidence-gathering time grows; concurrent commits stale it (this
   already burned TASK-0002 once — single-writer discipline at gate time,
   ledger-only commits after).
4. **The browser gate can't see the PII boundary or below-UI shapes.** DoD
   claim 4 and every `below_ui_reachable` claim are API/DB-level by
   construction. Reviewers must not treat a green browser_qa as covering them —
   the risk YAML's `kind:` fields are the guard.
5. **Reconciliation planned from the start.** `predicted_files` in TASK-0004 is
   the honest pre-code prediction; completion requires `retrieve.py --reconcile`
   and the reconciliation block BEFORE anyone writes `complete` (Phase 0/1's
   exact miss). Expect `unpredicted` entries (compose file, conftest seams) —
   that is the mechanism working, not a failure.
6. **risk.py verify re-dumps the YAML and strips every comment** (observed
   live on TASK-0004.risk.yaml: one `verify` run erased all header comments,
   including the implementer's stamp-on-start duty note). Restored, and noted
   in the file itself — but this is a harness defect to route to the risk.py
   owner: the tool that protects property framing destroys the prose context
   around it on every run.
7. **Non-determinism budget.** Embeddings: deterministic baseline provider makes
   retrieval-preview assertions exact in slice 1. When DEC-04 lands a real
   provider, similarity assertions become flaky by nature — plan provenance/
   set-membership assertions, never score-equality, in every proof written now.

---

## 7. Execution order (for the implementing agent)

1. Green baseline (prerequisite zero — harness units own it).
2. Freeze `docs/specs/phase2-contracts.md`; retrieve.py run fills
   TASK-0004.retrieval; agent + worktree recorded; stamp
   `implementation_started_at` per surface as its code begins.
3. Commit series: (a) verify_session fail-closed + pool + request-state fixes,
   RED tests first per house rules; (b) migrations 0006+ and domain/ports;
   (c) pipeline + adapters + routes (sanitize-before-persist structural);
   (d) new draft invariants + their proofs; (e) frontend sources page + preview;
   (f) e2e specs incl. adversarial trio (role-variant journey,
   transport-failure injection on train, keyboard-path disable confirmation).
4. Gate choreography per §6.3; risk.py verify must pass with every blocking
   claim proven at HEAD; reconciliation; then — and only then — `complete`.

---

## Addendum — two defects found during the Phase 2 handoff (2026-08-26)

Found by running the browser suite against a stack that had been up 23 hours,
not by inspection. Both belong in Phase 2's prerequisite list.

**A. The e2e suite creates fixtures and never cleans them up.** The database had
accumulated **2002 agents**. Every spec that calls `createAgent` leaves its
agent behind, so the environment degrades monotonically with every run. Six of
ten specs failed on `expect(locator).toBeVisible()`; a `docker compose down -v`
and reseed returned the suite to 10/10, which confirms the cause.

This is the unintended cost of a correct earlier fix. Specs were changed to
create their own agents precisely so they would stop depending on mutable seed
state — right call, and it closed a real defect. Nobody added teardown, so
fixture ownership without fixture disposal simply moved the pollution from
"shared seed row" to "unbounded growth". Owning a fixture means creating AND
destroying it.

**B. The agents list has no pagination.** At 2002 rows the page is unusable and
the created agent is not reachable, which is what actually broke the assertions.
This is a real product defect, not test debt: any workspace that accumulates
agents over time hits it. It has no entry in the 28-defect register.

Both matter for Phase 2 specifically. Ingestion creates far more rows than agent
CRUD does — sources, jobs, chunks, embeddings — so an unbounded-growth failure
mode and an unpaginated list are the shapes most likely to recur, at higher
volume, in the phase about to start.
