# Release notes — Phase 2, slice 1: Knowledge sources & training pipeline

**Task:** TASK-0004 · **Status:** `complete` (harness `check.py` exit 0 at `152eb5d`) · **Branch:** `dev`, 74 local commits since `05d62ec`, **not pushed** · **Date:** 2026-08-28

Frozen contract: `docs/specs/phase2-contracts.md` (+ amendment §3.1). Design record: `ADR/0037`. Plan: `docs/phase2-plan.md` §2.

---

## 1. What shipped

### Backend
| Area | Delivered | Where |
|---|---|---|
| Connection pool (prerequisite) | One lifespan-managed `asyncpg.Pool` replaces all 16 per-call `asyncpg.connect` sites (repository ×14, health, seed). Sizes from `DATABASE_POOL_MIN_SIZE`/`MAX_SIZE` (validated). | `api/main.py`, `api/repository.py`, `api/tenancy.py`, `api/config.py` |
| Session hardening (prerequisite) | Validly-signed cookie with non-UUID `user_id` → 401, was 500. Non-JSON payload pinned as already fail-closed. | `api/auth.py` |
| Schema | Migrations `0006` (`knowledge_sources`, `knowledge_source_versions` w/ immutability trigger + legal status transitions, `ingestion_jobs`) and `0007` (`knowledge_chunks`, `vector(64)`, HNSW cosine index). Both applied + downgrade/upgrade round-tripped on the compose stack. | `migrations/versions/0006_*`, `0007_*` |
| Domain & ports | `KnowledgeSource`, `SourceVersion`, `IngestionJob`, `ChunkProvenance`, `derive_source_status`; new `KnowledgeIngestion`, `EmbeddingProvider`, `ChunkingStrategy` ports (existing `KnowledgeEngine` port unchanged). | `domain/knowledge.py`, `ports/knowledge_ingestion.py` |
| Pipeline | Sanitize (PII → typed tokens) **before any persistence** → fixed-window chunking (800/100 chars, env) → deterministic offline embedding (sha256-seeded, 64 dims) → stage → **atomic activation** via compare-and-set on `active_version_id`. Hash-identical retrain copies the previous chunks instead of re-embedding. Failure-injection seam for tests (gated by settings **and** `ENVIRONMENT=development|test`). | `adapters/knowledge/*`, `api/repository.py` |
| HTTP surface (8 routes) | `GET/POST /knowledge/sources`, `GET/PUT/DELETE /knowledge/sources/{sid}`, `POST …/train` (202, inline run, pollable), `GET /knowledge/jobs/{id}`, `POST /knowledge/retrieval-preview`. Paging per Phase 1 §6.1 rules; reject-never-clamp validation; audit event per mutation in the same transaction. | `api/routes/knowledge.py` |
| Roles | viewer: list/read/preview · editor+: create/edit/disable/train · non-member: 404 identical to nonexistent agent. | `phase2-contracts.md` §5 |
| Seed | `viewer@acme.com` (viewer role) added to the demo workspace for role-variant testing. | `api/seed.py`, `adapters/platform/identity.py` |

### Frontend
- **Build → Data sources** page (`/agents/[agentId]/build/data-sources`): list with status/active-version/error, add & edit text and Q&A sources, Train with job status, keyboard-operable disable confirmation, retrieval-preview panel with provenance. Role-aware controls. Typed `apiClient` methods + pure helpers with vitest coverage (74 tests).

### Verification at HEAD
- `pytest`: 979 passed (incl. 30 live-Postgres `infra` tests) · `mypy`: clean, 217 files · `tests/harness`: 600 · vitest: 74 · Playwright headed: **25/25**, 0 leaked fixtures · risk YAML: **24/24 claims proven** · four invariants added/updated (`INV-KNOW-0001` provenance, `INV-KNOW-0002` activation atomicity [critical], offline-path, PII persistence boundary).
- Definition-of-done journeys proven in a real browser: train-and-preview, edit-then-preview-unchanged-until-retrain, failed-train-leaves-previous-serving, disable-removes-chunks (keyboard path), role-variant (builder vs viewer), cross-tenant not-found.

---

## 2. What is NOT in this slice (deliberate)
| Deferred | Target | Reason |
|---|---|---|
| File uploads (type/size limits, malware hook, storage UI) | Slice 2 | Untrusted-binary parsing is its own defect surface; text/Q&A proves the spine first. |
| URL fetch / crawl (SSRF guard, canonicalisation) | Slice 3 | Needs a fake-transport seam and its own risk YAML. |
| Nightly 02:00 UTC sync (ADR 0003 rule 1) | Slice 3 / Phase 7 | Manual trigger ships now; a cron has no browser-observable outcome. |
| Reranking, freshness, Bayesian source authority (ADR 0001/0002) | Phase 3 | No conversation runtime consumes retrieval yet; ranking quality is unverifiable. Preview returns raw cosine order. |
| Real embedding providers | When DEC-04 resolves | Env-selected provider port makes it a config change. Only `deterministic` exists; **not** semantic. |
| Re-enable a disabled source | Unscheduled | Tombstone only; no route. Recorded in contracts §1. |
| Train escalation to admin for published agents | When a runtime reads knowledge | Amendment trigger recorded in contracts §5. |
| Notion / ticket imports | Post-MVP | Product plan defers. |

---

## 3. Known defects & limitations
| # | Item | Severity | Disposition |
|---|---|---|---|
| D1 | **Data sources page is unstyled** — functional, all testids present, but renders as bare list/inputs (no design-system classes). | Cosmetic | Follow-up; cosmetic-tier task. |
| D2 | **Failed-train error text is raw**: injected failures surface as `KNOWLEDGE_INGESTION_FAILURE_INJECTION=true`; runner errors are `str(exc)` truncated to 500 chars — user-visible, never a traceback, but not friendly. | Low | Map runner exceptions to short messages in a follow-up. |
| D3 | **Cross-tenant reverse leg not browser-proven** — no workspace-B member is seeded, so "B-member requests A's sources" and "identical corpus trained in B" are unproven in e2e. API-level isolation is proven in both directions the query shape allows. | Medium (test gap, not product gap) | `LIM-knowledge-cross-tenant-reverse-leg`, accepted, review by **2026-11-30**; must close before any shared-staging deploy. |
| D4 | **Deterministic embeddings return negative/meaningless scores** for unrelated text (`score = 1 − cosine distance` over a hash-seeded space). | By design | Not a bug; real provider is a config change. |
| D5 | **Preview limit / QA bounds are literals** (`_QA_MAX_PAIRS=500`, `_QA_FIELD_MAX_CHARS=4000`) — contract constants, not env. `KNOWLEDGE_MAX_CONTENT_CHARS` and `KNOWLEDGE_PREVIEW_MAX_LIMIT` are env. | Info | Per contract §1. |
| D6 | **Failure-injection flag is armed in the dev compose stack** (`KNOWLEDGE_INGESTION_FAILURE_INJECTION=true`). Refused by `Settings` outside `development|test`; still requires explicit `inject_failure: true` per request. | Info / dev-only | Keep unset in any non-dev env. |
| D7 | Job status is stored, not derived; `ingestion_jobs` has no immutability trigger (progress updates in place). | Info | Per contract §2. |

---

## 4. Process record (for auditors)
- Every group RED→GREEN in separate commits, **except** `9f4bca3` (repository knowledge methods landed as one GREEN; behaviour proven afterwards by live-DB tests `5a7ce3d`). Recorded in `TASK-0004.yaml`.
- Review findings acted on: pool sizes as literals → `Settings` (`2c3d5d6`/`eeacb63`); hash short-circuit activated a chunkless version (preview emptied on identical-content retrain) → RED `45f46c4`, GREEN `3429a4d`; now `EXP-0010`.
- Contract amendment §3.1: `KNOWLEDGE_EMBEDDING_PROVIDER` defaults to `deterministic` rather than refusing when unset (reasoned; production "unset → refuse" deferred to the first real provider).
- Fix 16 (analysis-before-change): U1 landed; **U2–U10 parked** — harness-tool commits stale every gate, so they run as a separate batch with one re-gate.
- Stray `.zshrc` (contained a credential path) removed from the repo root on owner instruction 2026-08-28.

## 5. Operating notes
- Migrations apply only via the compose `migrate` service; the DB is at `0007`.
- Endgame trap for the next task: `TASK-NNNN.analysis.yaml` is **not** an attestation path until fix 16 U3 — land all analysis edits before gate evidence.
- Screenshots of the eight browser journeys were captured in the session scratchpad (ephemeral); ask to have them copied into the repo.
