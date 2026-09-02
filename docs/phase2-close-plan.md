# Phase 2 close-out plan — TASK-0015 and TASK-0016

Written 2026-08-30 at `phase-2` HEAD 3b9e9a5 (`check` = 0 blocking / 10 warnings).
Execution model: `docs/phase2-remaining-plan.md` §7–§8 (scope), `.harness/checkpoints.md`
checkpoint 003 (state), `docs/controlplane/subtasks.md` (subtask sidecars), this file (order).

## 0. Trigger

**Status 2026-08-30 (later session):** steps 1–2 DONE. TASK-0015 complete, merged to
`phase-2` at b7044de (gates pass at 9c4373f, agentic pass 697a13a, EXP-0022..0026), not
pushed. Window #2 done: TASK-0016 worktree `../wt/TASK-0016` exists with `.env`/npm
installed; briefs `.harness/briefs/TASK-0016.*` and sidecar
`.harness/tasks/TASK-0016.subtasks.yaml` are installed; kickoff/factory point at 0016;
LIM-live-stack-test-races root cause corrected. Deviation from step 2 `.9`: NO
intermediate re-gate — ONE batch re-gate of all 16 tasks at final HEAD after 0016 merges
(step 4). Known from 0015.8: the retrieval-preview panel never renders `page:` — 0016.4
must. In the next session say:

> Resume Phase 2: execute docs/phase2-close-plan.md step 3 (trimmed
> 2026-08-30: .6 merged into .7 verbatim; a11y = existing file-journey
> precedent). Start TASK-0016 in ../wt/TASK-0016 — briefs installed;
> dispatch .1 (opus).

Original trigger (historical):

> Resume Phase 2: execute docs/phase2-close-plan.md from step 1. Start TASK-0015.

That is enough: memory holds the execution model (worktree per task, subtask sidecars,
Opus builds complex / Sonnet builds routine / Opus reviews every slice, Fable orchestrates),
the traps, and the re-gate recipe.

## 1. Pre-gate window (first commit of the session, BEFORE any gate runs)

One batch of non-attestation ledger/doc writes, because every such commit after a gate
re-stales all gates:
1. `.harness/sanctioned-exceptions.yaml`: limitation `LIM-live-stack-test-races` — 4 infra
   flakes / 27 gate runs in the 2026-08-30 batch (Postgres SSL-upgrade refusal; blob
   reconciler row race; fixture-disposal concurrency; one Playwright 30 s timeout); root
   cause: backend infra tests share the compose database with the live `reconciler`/`worker`
   containers. Logs: `.harness/evidence/regate-2026-08-30/` (gitignored). `review_by`
   2026-09-30. Candidate fix (TASK-0015 subtask .7 below).
2. `.harness/kickoff.yaml`: "a batch re-gate follows" → "re-gated at 3b9e9a5"; `active_tasks`
   → TASK-0015; `last_verified_commit: 3b9e9a5`.
3. Any `check --write` restamp (only if invariant proofs changed); INV restamps.
4. Create the TASK-0015 worktree and records (they are attestation-only, order-free).

## 2. TASK-0015 — URL snapshot model and synchronisation

Contract amendment **§15** (next free number; §14 = kernel, §17 = preview), migration
`0011_knowledge_pages`, ADR 0042 (snapshot/differential-reuse posture; 0040 = kernel, 0041 =
file processing). Worktree `../wt/TASK-0015`, branch `task/0015-url-sync`, shifted compose ports
(3400/8400/55832/6779/3710, project `task-0015`), `.env` copied, `PYTHONPATH=src`, npm install
in `frontend/` and `e2e/`.

Subtasks (sidecar `TASK-0015.subtasks.yaml`; briefs `.harness/briefs/TASK-0015.N.md`, written
by an Opus brief-writer from plan §7 + contracts, installed by Sonnet; disjoint `owned_paths`):

| id | title | model | depends |
|---|---|---|---|
| .1 | Contracts §15 + ADR 0042 + `TASK-0015.risk.yaml` (surface `url-sync`, production_impacting) + analysis (feature/full) | opus | — |
| .2 | Migration `0011_knowledge_pages`: `knowledge_pages`, `knowledge_page_versions` (immutable, trigger like 0006/0009), `knowledge_source_version_pages` membership, `knowledge_chunks.page_version_id` nullable, `knowledge_pages.tombstoned_at`; repository Protocol methods; migration drift/parity tests | opus | .1 |
| .3 | Crawl orchestration in the worker: seed/sitemap → SafeHttpFetcher (0014) → parse (existing sandbox, HTML → text) → sanitize → per-page version with `content_sha256`; **differential reuse** (equal sha → membership row referencing the existing page version, chunks by reference); per-page failures don't fail the snapshot; retries 3× backoff; `KNOWLEDGE_CRAWL_CONCURRENCY`/`PER_HOST` (4/1); wall-clock cap; activation via existing CAS | opus | .2 |
| .4 | Sync semantics: job kinds `source_sync`, `agent_sync` (`POST /knowledge/sync`, admin), `sync_due` enqueue for `next_sync_at ≤ now` + `schedule_enabled`; backoff 1h→4h→24h on failure, `last_sync_error` translated; files never re-synced; supersession/409 rules from 0010 | opus | .2 |
| .5 | Retrieval join: chunks → page versions → membership of the **active snapshot**; provenance `page: {canonical_url, page_version_id, fetched_at}` in retrieval preview; tombstone = membership absence | sonnet | .2 |
| .6 | **DEC-04**: `openai_compatible` `EmbeddingProvider` adapter — base URL + model id + key from env via `api/config.py`, no literals; `deterministic` stays default; "unset in production → refuse" now; offline tests with an injected HTTP transport through `SafeHttpFetcher`? — no: embeddings are an outbound call too, so route through the single-egress connector or record an explicit, reviewed egress exemption in §14.11 (owner decision needed at brief time — default: exemption, narrowly pinned, like clamd) | opus | .1 |
| .7 | Test isolation fix for `LIM-live-stack-test-races`: backend infra tests get their own database (`E2E_DATABASE_URL`-style resolver already exists) or the compose test profile stops `reconciler`/`worker` during gates — class fix, RED with the recorded flake shapes | opus | — |
| .8 | Headed browser proof: existing e2e suite + a sync smoke via API + the retrieval-preview provenance visible in the existing preview UI (no new pages until 0016) | sonnet | .3–.5 |
| .9 | Endgame (orchestrator): retrieve, risk verify, gates, independent agentic review, reconcile, complete, EXP records, merge, **single re-gate pass** | fable | all |

Parallelism: .1 → (.2, .6, .7) → (.3, .4, .5) → .8 → .9. Every subtask: RED→GREEN separate
commits, sidecar `running/done/blocked` + `summary_plain` + `blocking_reason_plain`, independent
Opus review before acceptance (adversarial cases outside the builder's), fixes RED-first.

Gates to expect: `developer_loop` (pytest incl. new migration/parity tests, mypy, frontend
lint/typecheck/vitest), `agentic_loop` (review.py, reviewer ≠ agent), `browser_qa` headed
(never skipped — backend task still runs the full suite; TASK-0010/0014 precedent).

## 3. TASK-0016 — corpus management interface

Contract amendment **§16**, no migration expected (re-enable is a state flip on existing
columns; verify). Worktree `../wt/TASK-0016`, branch `task/0016-url-ui`, ports 3500/8500/55932.

| id | title | model | depends |
|---|---|---|---|
| .1 | Contracts §16 + risk (surface `corpus-management-ui`) + analysis | opus | — |
| .2 | API: `POST /sources` with `source_type: url` + `crawl_config` validation (seed 1..20, sitemap 0..5, allowed_domains default = seed hosts, path_rules deny-wins, max_pages/depth bounds, allowed_ports, schedule); `PUT` records `crawl_config_update` audit, no version; `Source.url {crawl_config, sync_state}`; `GET /sources?q=&source_type=&status=` | opus | .1 |
| .3 | API: `POST /sources/{sid}/enable` (audit, no active version), `POST /knowledge/sources:bulk` (ids 1..100 dedup, train/disable/enable, per-id results in request order, non-member 404 twin, out-of-agent ids `not_found`) — route-count pins move with the routes | opus | .1 |
| .4 | Frontend: URL source create/edit form (crawl_config fields, validation messages translated), sync-state block, per-page failures list, latest-vs-active preview drawer reuse (§17), provenance `page:` in preview | sonnet | .2 |
| .5 | Frontend: search/filter (`q`, type, status), bulk selection on current page, typed-count confirmation for bulk disable, re-enable with "must train again" notice | sonnet | .3 |
| .7 | Headed proofs 1280/390 + a11y for the whole URL journey (a11y scoped to the existing `knowledge-file-journey-a11y.spec.ts` accessible-name/keyboard/announced-state precedent; no new a11y library) + poisoned-content claim (plan §8.3: chunk/preview text renders as text nodes only, vitest + Playwright, no active markup/link execution — merged in verbatim from the former `.6`, owner decision 2026-08-30); closes route-coverage invariant for any new page | sonnet | .4, .5 |
| .8 | Endgame + re-gate | fable | all |

Parallelism: .1 → (.2, .3) → (.4, .5) → .7 → .8.

## 4. Phase 2 launch (plan §12)

After 0016 completes and `check` = 0 blocking: release notes rev 8, progress overview,
how-built Act, checkpoint 004; owner decides push + PR `phase-2 → dev` (first CI run for the
branch — `pull_request` triggers are unfiltered). Then Phase 3 entry (DEC-04 now resolved).

## 5. Standing rules (do not relearn)

- Model tiering by difficulty; Fable never types routine code; every slice independently
  reviewed; reviewer ≠ implementer; adversarial cases beyond the builder's.
- Worktrees: `PYTHONPATH=src`, copy `.env`, `npm install` twice, shifted ports + distinct compose
  project, `docker compose --profile clamd down`, screenshots outside the repo
  (`E2E_SCREENSHOT_DIR`), gates from a clean shell (gate.py spreads `os.environ`).
- Ledger YAML: quote flow-list paths with `[`/`(`; normalize via `write_yaml_atomic`; never
  `check --write` in a worktree; never hand-write `agent:` blank.
- Non-attestation writes (invariant stamps, evals README, kickoff, docs outside the allowlist,
  factory.yaml) land BEFORE the first gate of a batch; after that only `TASK-DDDD.yaml`/`EXP-*`.
- Silent agent ≠ progress: poll its worktree after ~30 min; the panel's stall strip is the
  mechanical signal. Never let a gate write sit uncommitted.
- Control panel: `python3 -m tools.controlplane --root . --no-verify --stall-minutes 30` →
  http://127.0.0.1:8765; register each task worktree in `.harness/factory.yaml` `worktrees:`
  (that file is non-attestation — do it in the pre-gate window).

## 5. Post-close plan (written 2026-09-02, session 01N2FSc3VCYcmj89TaZDmNyM)

Phase 2 is complete: proof sha `04eab00` (check exit 0), pushed at `cc6b44b`,
PR #1 `phase-2 → dev` refreshed. CI ran for the first time and failed on a
stale pin, which reorders the next steps.

### Session A — CI truth + merge (short)

1. `.github/workflows/harness-check.yml:55` pins
   `test_check.py::test_check_against_real_repo_produces_no_findings_beyond_sanctioned_exceptions`,
   a node id deleted during the harness fix program → pytest exit 4, all
   other jobs skip. Fix is NOT just renaming: decide the CI policy first —
   a naive `tools.harness.check` in CI goes red on every post-gate doc
   commit (staleness is by design; `04eab00` is the proof sha). Options:
   run check at the PR's recorded proof sha; or teach CI the attestation
   allowlist; or scope the CI job to schema/anchor checks and leave
   provenance to the local re-gate discipline. Decide, fix workflow,
   re-run checks on PR #1.
2. Owner merges PR #1 into `dev` when green (merge target is dev, not main;
   the push-to-main gate does not apply).

### Session B — the harness batch (the recorded between-tasks window)

Everything here stales gates, so it lands as ONE batch ending in ONE re-gate:
- fix 16 U2–U10 (parked 2026-08-27; memory `harness-fix16-analysis-before-change`).
- Mechanisms earned this task (carry-forwards items 8/8a + this session):
  frozen-proof-id cross-check across the four restatements; fake/Protocol
  agreement check; auto-populate/validate the hand-maintained `commits:`
  first-parent chain (three mechanical failures paid for that field).
- R3: add the §16.1 `allowed_ports` bound as a contract line + validation.
- Housekeeping while gates are already staled: compose-DB prune of leaked
  infra-test sources (blobs-first delete order — the 2026-08-31 prune rolled
  back on the blobs FK), worktree/branch cleanup (`wt/TASK-0016*`, all
  merged), LIM-live-stack-test-races review (due 2026-09-30).

### Session C — Phase 3 entry (playground + conversation runtime)

Entry blocker (DEC-04) resolved and shipped. New capability → HARNESSED_LOOP
design protocol: contracts, ADRs, TASK-0017+ breakdown. Fold in R1
(select-all >100 makes bulk unusable at scale) and R2 (N+1 sync-state reads
on the unpaginated path) as the hardening precursor or the first
corpus-touching task — a playground meeting a large corpus is what makes R1
urgent. The poison corpus (`tests/fixtures/poison/`) is retained for Phase
3's prompt-boundary claims (the half §16 explicitly did NOT make).

### Next-session trigger

> Resume: execute docs/phase2-close-plan.md §5 session A — decide the
> harness-check CI policy, fix .github/workflows/harness-check.yml:55's
> stale node id, get PR #1 green for the owner's merge. Then §5 session B
> (harness batch, one re-gate). State is in memory
> `task-0016-complete-2026-08-31` and
> `.harness/briefs/TASK-0016.endgame-carryforwards.md`.
