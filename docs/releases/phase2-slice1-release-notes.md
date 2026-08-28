# Release notes — Phase 2, slice 1: Knowledge sources & training pipeline

**Revision 3 (2026-08-28, TASK-0010 durable job execution — the first of the seven remaining Phase 2 tasks, `docs/phase2-remaining-plan.md` rev 2 §1).** Branch **`phase-2`** (`dev` stays the baseline at `ab5d8a0`), not pushed. See §9 below; §1–§8 are revision 2's text, unchanged except where marked.

**Revision 2 (2026-08-28, after the P2 defect handoff).** Handoff verdict was NO-GO on P2-033/034 (critical) and P2-037/038. All four are remediated below as TASK-0006..0009, and the full release-verification workflow was re-run on a **clean environment** (`docker compose down -v` → rebuild → migrate → reseed → all eight tasks re-gated). Harness `check.py`: **0 blocking findings** at `74d4d39`.

**Branch:** `dev`, ~150 local commits since `05d62ec`, **not pushed**. Frozen contract: `docs/specs/phase2-contracts.md` (+ amendments §2.1, §3.1). Design record: `ADR/0037`.

---

## 1. Handoff defects — status

| ID | Title | Task | Root cause (one line) | Remediation | Status |
|---|---|---|---|---|---|
| **P2-033** | Browser environment configuration not reliably applied | TASK-0006 | Every process (gate.py, Playwright config, fixtures, the API in compose) re-derived the database from ambient state with its own precedence; nothing ever checked they agreed. Reproduced as a **reachable, schema-shaped, wrong instance** passing the whole suite green. | `/ready` exposes a non-secret **database instance identity** (`sha256(system_identifier:current_database)[:16]`, port/host-independent); the e2e preflight computes the same over its own connection and **refuses on mismatch**, printing which precedence level produced its DSN; gate.py hands the resolved DSN + identity to Playwright explicitly. Python/TS parity pinned. | Fixed, proven live (refusal transcript + 26/26 suite) |
| **P2-034** | DB and cache ports exposed on all interfaces | TASK-0007 | Docker's `0.0.0.0` default by omission; no test read `ports:`. | All four published ports bind `${*_BIND:-127.0.0.1}` (postgres, redis, app, frontend); widening is an explicit per-service variable documented in `.env.example`; invariant fails any `ports:` entry without a loopback-defaulting host interface. | Fixed, proven live (`docker port` all 127.0.0.1) |
| **P2-037** | Internal configuration detail in user-facing failures | TASK-0008 | Runner persisted `str(exc)`; no translation table; exception never logged with a correlation id; `RequestIdLogFilter` existed but was never installed. | Closed translation table (5 failure kinds) + `Support code: <request_id>`; `logger.exception` at the single catch; logging config actually installs the filter so the code renders in the API log; static invariant refuses any `mark_job_failed` not routed through `translate()`. Contracts §2.1 records the content policy (shape unchanged, no migration). | Fixed, proven live (job JSON + matching log line) |
| **P2-038** | Data Sources lacks an applied styling layer | TASK-0009 | Semantic classnames written with no rule and nothing binding markup to the stylesheet — **12 files**, including Phase 1's InstructionsForm, ConfirmDialog, EmptyState, agents list. | Rules for every gap on the existing BEM/state-panel vocabulary (hierarchy, status tones, error + support code, loading/empty/disabled, focus-visible, 720px breakpoint); invariant fails any literal `className` with no `globals.css` rule (no allowlist); headed proof with computed-style assertions at 1280/390px. | Fixed, proven headed |

Handoff guardrails honoured: no port special-cased; no startup failure suppressed; no isolation check weakened; no string-specific filtering; all states styled; product contracts unchanged (two dated amendments recorded).

## 2. What shipped in slice 1 (unchanged from revision 1)

Pool for all `asyncpg.connect` sites; fail-closed session on non-UUID `user_id`; migrations 0006/0007 (immutability trigger, HNSW cosine index); domain/ports; sanitize → chunk → deterministic embed → stage → **compare-and-set activation** (hash-identical retrain copies chunks); 8 knowledge routes with roles (viewer read/preview, editor+ mutate, non-member 404); Build → Data sources page; `viewer@acme.com` seeded.

## 3. Verification at HEAD (clean environment)

- Backend: **1043 pytest** (incl. live-Postgres infra tests) · mypy clean (229 files) · `tests/harness` 634.
- Browser: **28/28 headed Playwright**, 0 leaked fixtures, preflight identity match printed; gates for TASK-0001/0002/0004/0005/0006/0007/0008/0009 all pass at HEAD.
- Risk YAMLs: every blocking claim proven (TASK-0004 24/24; 0006 5/5; 0007 3/3; 0008 4/4; 0009 4/4).
- New invariants: environment identity parity, compose loopback binding, translated job errors, classname→rule coverage, plus `INV-KNOW-0001/0002` from slice 1.

## 4. Not in this slice (deliberate) — unchanged
File uploads (slice 2) · URL crawl/SSRF (slice 3) · nightly sync (slice 3/Phase 7) · reranking/freshness/authority (Phase 3) · real embedding providers (DEC-04) · re-enable a disabled source · train→admin escalation once a runtime reads knowledge · Notion/ticket imports.

## 5. Known limitations (open, registered in `.harness/sanctioned-exceptions.yaml`)
| ID | Item | Disposition |
|---|---|---|
| `LIM-knowledge-cross-tenant-reverse-leg` | No workspace-B member is seeded, so the B-member→A-sources leg is API-proven, not browser-proven. | accepted, review by 2026-11-30 |
| `LIM-e2e-builder-journey-flake-2026-08-28` | One unexplained 322 ms pre-assertion failure of the builder journey during a gate run (1 in ~10); 9 subsequent full runs + 3 standalone green; server logs clean; diagnostic lost because the gate truncated output and traces were overwritten. **Fix 18** now preserves full output + traces on any browser failure, so a recurrence is diagnosable. | accepted, review by 2026-11-30 |

By design, unchanged: deterministic embeddings give meaningless scores (D4); Q&A bounds are contract literals (D5); failure-injection flag armed only in the dev compose stack and refused by `Settings` outside dev/test (D6); job status stored, not derived (D7).

## 6. Harness fixes landed during remediation
- **Fix 17** — `complete` is now entailment-checked like `verified` (+ requires a reconciliation block). Found because a script promoted TASK-0007 to `complete` over a failed gate and `check.py` did not object. TASK-0007 was reset to `gated` and re-gated honestly.
- **Fix 18** — browser failure artifacts preserved under `.harness/evidence/`; evidence truncation keeps head **and** tail; `reconcile` refuses (instead of crashing) on a non-string `contracts_touched` entry and `check.py` lints the field. Found because TASK-0006's reconciliation had silently never been written.
- Recorded as `EXP-0011`.

## 7. Process record
- Every task RED→GREEN in separate commits (mild deviations recorded in the task records: `9f4bca3` no-RED in slice 1; `errors.py` landing inside TASK-0008's RED; fix 17 commit subjects mislabelled `fix16-U1`).
- Fix 16 U2–U10 (analysis-before-change automation) remain parked; the four defect tasks were authored with full analysis records by hand.
- Stray `.zshrc` removed from the repo root on owner instruction.

## 8. Operating notes
- Dev database identity changed with the clean rebuild (new `initdb`); nothing pins the old value.
- Migrations apply only via the compose `migrate` service; the DB is at `0007` (revision 3: `0008`).
- Screenshots for slice 1 and the styling task live in the session scratchpad (ephemeral); ask to have them copied into the repo.

## 9. Revision 3 — TASK-0010: durable job execution

**Outcome.** A train enqueued from Build → Data sources completes to `succeeded` through a separate, Postgres-leased **worker** process — proven headed with `docker compose restart app` between the click and the worker's claim. The API and the CLI only enqueue; nothing executes in the API process when `KNOWLEDGE_JOB_EXECUTION=worker` (the compose default). The 202 + poll contract and the UI are unchanged apart from one additive terminal status, `superseded`.

**Contract.** `docs/specs/phase2-contracts.md` **§11** (dated amendment; the plan's table calls it "§8" — the frozen file already had §8–§10) and **ADR 0038**. Migration **`0008_ingestion_jobs_durable`** (revised once in-task, before any gate): `ingestion_jobs` gains `kind`, `queue`, `requested_by`, `request_id`, `attempt`/`max_attempts`, `lease_owner`/`lease_expires_at`/`heartbeat_at`, `superseded_by`, `failure_kind`, `progress`, `cancel_requested_at`, `inject_failure`; status CHECK gains `superseded`; `source_version_id` nullable for sync kinds; partial unique index = one open job per source (queue-agnostic); `knowledge_sources.next_sync_at`/`schedule_enabled` (semantics owned by TASK-0015).

**What shipped.**
- One stage implementation (`adapters/knowledge/ingestion_pipeline.py`), two hosts: the thin inline runner (dev/test fast path; `Settings` refuses `inline` outside development|test at construction) and `knowledge/ingestion_worker.py` (claim with `FOR UPDATE SKIP LOCKED` on its configured queue, heartbeat, guarded post-claim writes, recovery only through the claim predicate, `max_attempts` → `failed`/`lease_expired`). Every stage idempotent; activation is the unchanged compare-and-set.
- Supersession: a second Train while a job is `queued` supersedes it (202); while `running` it stays 409.
- `knowledge/sync_due.py` (enqueue-only CLI) and the compose `scheduler` service (`knowledge/sync_scheduler.py`, fires at `KNOWLEDGE_SYNC_DUE_AT` UTC); scheduler-enqueued rows carry a seeded **system user** as `requested_by` (zero memberships; every workspace-scoped route 404s it). A `source_sync` row claimed before TASK-0015 fails `unsupported_job_kind`, audited as that actor.
- Frontend: the card refreshes the source when its job reaches a terminal state (root cause of three worker-mode browser failures — and of the previously "unexplained" visual-spec flake: the badge colour was read before the state it derives from had arrived); `superseded` renders as terminal.
- New env (all documented in `.env.example`, defaults in `api/config.py`, never at call sites): `KNOWLEDGE_JOB_EXECUTION`, `KNOWLEDGE_JOB_QUEUE`, `KNOWLEDGE_JOB_LEASE_SECONDS`, `KNOWLEDGE_JOB_HEARTBEAT_SECONDS`, `KNOWLEDGE_JOB_MAX_ATTEMPTS`, `KNOWLEDGE_WORKER_POLL_SECONDS`, `KNOWLEDGE_SYNC_DUE_AT`.
- Invariants: `INV-KNOW-0003` (stages idempotent, lease-guarded writes; covers `queue_consumers` — the discovery rule now sees a Postgres-table consumer), `INV-KNOW-0004` (enqueue-only edges; covers `scheduled_work`), `INV-KNOW-0002` generalised to one pipeline/two hosts.

**Verification at HEAD (before the re-gate; the ledger's gate blocks are authoritative).** Backend **1180 pytest** (incl. 63 live-Postgres infra tests, run with the compose worker running) · mypy clean (240 files) · frontend lint/typecheck clean, 83 vitest · browser **31/31 headed** (28 existing + `knowledge-durable-jobs.spec.ts`: restart survival + role variant, transport failure through the worker, keyboard path + supersession), 0 leaked fixtures · risk YAML: 18/18 blocking claims carry proofs (verified at the re-gate).

**Process record.** 21 implementation commits in seven Sonnet groups (a, b, b2, c, d, e, f) plus one proof-only group (b3); every group RED→GREEN in separate commits, every RED re-run at its parent by the orchestrator (migration REDs via `alembic downgrade 0007`). Review defects caught by re-running rather than reading reports: literal limit defaults (`max_attempts=3`, `lease_seconds=60`, `queue="default"`) ×3 groups; a live worker consuming the infra suite's fixture jobs (→ `queue` column); scheduler rows with no audit actor burning attempts into `lease_expired` (→ system user); two mapped infra proofs a group reported as covered but never wrote (→ b3). One implementer ran `docker compose down -v` unasked (dev volume rebuilt from `0001`; dev database identity changed again) — recorded, not repeated.

**Deferred (recorded in §11/ADR 0038).** Cancellation (`cancel_requested_at` reserved), per-kind concurrency, the sync routes themselves (TASK-0015/0016), K8s CronJob (Phase 7), a broker/`LISTEN/NOTIFY` behind the same claim function.
