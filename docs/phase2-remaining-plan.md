# Phase 2 — remaining work: plan and design (revision 2)

Revision 2, 2026-08-28, after an external design review of revision 1. Every
"required revision" from that review is resolved below (§10 maps them); two
are resolved differently from the recommendation, with reasons (§10, R1 and
R8). Plan only — no source file changed. Extends `docs/specs/phase2-contracts.md`
by dated amendment, never by edit.

---

## 0. Where Phase 2 stands

`product_build_memory.md` §6 Phase 2: source CRUD for **files, text, URLs,
Q&A**; secure uploads (type/size limits, malware hook); URL fetch/crawl (SSRF
protection, domain/path rules, canonicalisation, crawl limits); **durable**
ingestion jobs; preview/filter/bulk/retrain/storage-usage UI; real
chunking/embedding adapters; atomic activation. **DoD:** a source update
changes retrieval only after successful activation; deleted/disabled sources
are excluded; tenant isolation and poisoned-document tests pass.

| Delivered (TASK-0004, 0006–0009) | Owed |
|---|---|
| text + Q&A CRUD, immutable versions, sanitize-first, chunk/embed (deterministic), stage, CAS activation, retrieval preview, roles, audit, paging | files: upload, storage, parse, malware hook, storage usage |
| Data sources UI (states, keyboard, responsive); translated errors + support code | URLs: fetch/crawl, SSRF, canonicalisation, limits, sitemap; differential re-sync; manual + nightly trigger |
| env-identity preflight, loopback binds, evidence retention | **durable** jobs (today's inline runner is request-bound and in-memory) |
| ADR 0003 rules 2–3 at train time | bulk, filter, search, latest-vs-active preview |
| | poisoned-document proof (narrowed, §8.4) |
| | real embedding provider — DEC-04 (§9) |

Phase 3 starts only after every task below is `complete` (owner decision
2026-08-28).

---

## 1. Delivery structure — seven gated tasks

Revision 1's two 40–50-commit tasks with one gate each are replaced by seven
tasks, each with its own analysis/risk records and its own re-gate, each
ending in a demonstrable outcome. There are no parent records — the harness
has no parent/child semantics and a gateless record can never be
`complete` (fix 17); slice identity lives in this table. Ids are assigned
here consecutively (TASK-0010..0016); revision 1's TASK-0010/0011 were never
created in the ledger, so nothing is consumed. One implementer at a time;
Fable plans/reviews; harness batch (fix 16 U2–U10) runs between tasks, never
inside one.

| # | Task | Outcome demonstrable at the end |
|---|---|---|
| 1 | **TASK-0010 Durable jobs** (foundation for everything after) | A train survives an API restart; a Postgres-leased worker executes it; abandoned work is recovered; the UI polls the same 202 contract. |
| 2 | **TASK-0011 File storage foundation** | Streaming upload/download through a blob ledger with reserved quota; orphans reconciled; agent- and workspace-scoped storage summaries. |
| 3 | **TASK-0012 Secure file processing** | MIME/magic policy, malware adapter, isolated parser subprocess with decompression/extraction limits, translated failures, poisoned-content boundary. |
| 4 | **TASK-0013 File product journey** | Upload → train → latest-vs-active preview → storage UI, headed proof, accessibility. |
| 5 | **TASK-0014 URL security kernel** | Canonicaliser, resolver, pinned-connection fetcher, redirect policy, robots/sitemap limits — proven with injected resolver/connector, no bypass. |
| 6 | **TASK-0015 URL snapshot model + sync** | Page identity / page versions / crawl snapshots with differential reuse; manual source sync, agent-wide sync, due-source enqueue command on the worker. |
| 7 | **TASK-0016 Corpus management UI** | URL create/edit, search/filter, latest-vs-active preview, bulk train, re-enable, per-page failures. |

Slice identity: files = TASK-0011–0013; URLs = TASK-0014–0016; TASK-0010 is
shared infrastructure.

**Contract amendments and migrations, assigned once:**

| Task | `phase2-contracts.md` amendment | Migration |
|---|---|---|
| TASK-0010 durable jobs | §8 | `0008_ingestion_jobs_durable` |
| TASK-0011 file storage | §9 (file domain + blob ledger + storage routes) | `0009_knowledge_files_and_blobs` (file enum member, version file columns, blob ledger, workspace_storage) |
| TASK-0012 file processing | §10 (limits, scan metadata, rescan) | `0010_knowledge_scan_metadata` (scan_signature_version, scanned_at; `rescan` job kind CHECK) |
| TASK-0013 file journey | — (UI only; preview `which=` route is §9) | — |
| TASK-0014 URL kernel | §11 (fetch posture, crawl_config shape) | — |
| TASK-0015 URL snapshots + sync | §12 (pages, snapshots, sync semantics) | `0011_knowledge_pages` |
| TASK-0016 corpus UI | §13 (URL CRUD, re-enable, bulk, search) | — |

---

## 2. TASK-0010 — durable job execution

**Why now, not Phase 7.** Slice 1's inline runner binds `actor_user_id` and
`request_id` in memory and runs inside the request; `ingestion_jobs` has no
attempt, lease, owner or kind columns. Crawling multiplies that risk. The
review is right that "durable ingestion jobs" cannot be claimed with an
`asyncio` task.

**Design (contracts amendment §8, migration `0008`)**
- Migration `0008_ingestion_jobs_durable`: `ingestion_jobs` gains
  `kind ('train'|'source_sync'|'agent_sync')`, `requested_by`, `request_id`,
  `attempt INT`, `max_attempts INT`, `lease_owner`, `lease_expires_at`,
  `heartbeat_at`, `superseded_by`, `failure_kind`, `progress JSONB`
  (crawl counters), `cancel_requested_at`. Existing rows backfilled
  (`kind='train'`, `attempt=1`).
- **Worker**: `python -m enterprise_support_agent.knowledge.worker`, a
  compose service (`worker`), claims with
  `UPDATE … SET lease_owner, lease_expires_at WHERE status='queued' OR
  (status='running' AND lease_expires_at < now()) … FOR UPDATE SKIP LOCKED`,
  heartbeats every N s, renews the lease, marks `failed` with a translated
  `failure_kind` after `max_attempts`. Every stage is idempotent: staging
  keyed by `(version_id, ordinal)` upsert, activation is the existing CAS,
  copy-chunks is idempotent by unique key. A crash after `queued` commit is
  simply a job the worker claims later — nothing to schedule in-process.
- The API **only enqueues** (train, sync, agent-sync); the CLI `sync_due`
  **only enqueues** — in TASK-0010 this is the enqueue path only: no due
  sources exist until TASK-0015 lands, so its proof is "selects exactly the
  due set" over fixture rows, not a vacuous zero; the scheduler is a compose `scheduler` service running
  the CLI at 02:00 UTC (K8s CronJob in Phase 7). Two schedulers cannot
  double-enqueue: `INSERT … ON CONFLICT (source_id) WHERE status IN
  ('queued','running') DO NOTHING`.
- `InlineIngestionRunner` becomes the **test double** and the dev fast path
  only when `KNOWLEDGE_JOB_EXECUTION=inline` (refused outside
  development|test). Compose default is `worker`. The 202 + poll contract
  and the UI are unchanged.
- Supersession: a new train on a source while one is queued marks the old
  one `superseded` (no double activation; CAS still guards).

**Proofs**: worker claims a queued job after API restart (infra, compose
restart of `app` mid-job); expired lease recovered by a second worker
instance; idempotent re-run of a half-staged version produces identical
chunk set; `sync_due` enqueues exactly the due sources and never executes;
UI polls to `succeeded` through the worker path (headed). Risk surface
`ingestion-job-lease` is `production_impacting: true`.

---

## 3. TASK-0011 — file storage foundation

**Domain (amendment §9, migration `0009`)**
- `KnowledgeSource.source_type` gains `file` — closed enum `text|qa|file`
  (URL is added by §13; every enum widening is an amendment).
- `SourceVersion` for a file version: `content` = extracted, sanitized text
  (written by TASK-0012's parse stage; empty until then, status `staged`);
  new nullable columns `file_name` (normalised, sanitized), `mime_type`,
  `byte_size`, `blob_id` (FK → `knowledge_blobs`), `blob_sha256` (over the
  raw bytes — provenance of the original), `scan_status
  ('pending'|'clean'|'flagged'|'skipped')`, `scan_engine`.
- Raw bytes live in the blob store, never in Postgres; the sanitize-before-
  persist invariant is restated as covering every **database row** derived
  from content (versions, chunks, embeddings, audit before/after) — the raw
  blob is the one recorded exception (ADR 0038, risk claim "raw bytes are
  never read by ingestion or retrieval after extraction").
- `Source` JSON gains `file: {name, mime_type, byte_size, scan_status,
  blob_state} | null`.

**Consistency protocol (replaces revision 1's "one transaction" claim).** A
filesystem write cannot join a Postgres transaction, so the blob has a
**ledger row** and a lifecycle:

- Migration `0009` (shared with the domain block above): `knowledge_blobs(id, workspace_id,
  agent_id, source_version_id NULL, key, expected_bytes, actual_bytes NULL,
  sha256 NULL, content_type, state ('reserved'|'written'|'finalized'|
  'orphaned'|'deleted'), created_at, finalized_at)`;
  `workspace_storage(workspace_id PK, used_bytes, quota_bytes, updated_at)`.
- **Upload protocol**: (1) `reserve` — one transaction locks the
  `workspace_storage` row `FOR UPDATE`, checks `used + expected ≤ quota`,
  inserts the blob row `reserved`, adds `expected_bytes` to `used`; (2)
  stream the body to a **temporary key** while counting bytes and hashing,
  refusing past `expected_bytes`/`KNOWLEDGE_UPLOAD_MAX_BYTES`; (3) blob row
  → `written` with actual size/hash; (4) processing (TASK-0012) produces the
  version; (5) **finalize** — one transaction: rename temp key → final key
  (rename is atomic on the local store), version row, audit event, blob row
  `finalized`, `used` adjusted to actual bytes. Any failure between steps:
  the row stays `reserved|written` and a **reconciler**
  (`knowledge.blob_reconcile`, run by the worker every K minutes and on
  demand) deletes temp objects older than T, releases their reservation,
  and flags `finalized` rows whose object is missing as `orphaned` (never
  served). Downloads and training accept only `finalized`.
- Quota = **finalized raw bytes** of all retained versions (historical
  included — stated in the UI as "stored files"); extracted text, chunks and
  vectors are Postgres and are not counted. Quota is workspace-level from
  `KNOWLEDGE_STORAGE_QUOTA_BYTES`; concurrent uploads cannot both pass
  because the check is under the row lock.
- **Streaming ports**: `BlobStore.open_write(key) -> AsyncWriter`,
  `open_read(key) -> AsyncIterator[bytes]`, `rename`, `delete`, `stat`.
  No `-> bytes` API. Local-disk adapter: root from `KNOWLEDGE_BLOB_ROOT`,
  directory mode 0700, keys are opaque UUID-derived paths (no user text in
  paths), symlinks refused (`O_NOFOLLOW`, path realpath check), S3-compatible
  adapter is a Phase 7 config change.
- **Routes** (contracts amendment §9):
  `POST /knowledge/sources/upload` (multipart; editor+), `PUT
  /knowledge/sources/{sid}/upload` (new version), `GET
  /knowledge/sources/{sid}/versions/{vid}/download` (editor+, audited
  `knowledge_source.download`, `Content-Disposition: attachment` with
  RFC 5987 encoded normalised filename, `X-Content-Type-Options: nosniff`,
  streamed), **`GET /knowledge/storage`** (agent-scoped: this agent's
  finalized bytes and version count; viewer+), and **`GET
  /api/v1/workspaces/{ws}/storage`** (workspace totals + `by_agent` only for
  agents the caller can read; admin/owner) — the two scopes the review asked
  to separate.
- Failed-upload audit: `knowledge_source.upload_refused` with
  `{reason_kind, byte_size, mime_declared}` only — never filename or content.
- Filenames: normalised (NFC, control chars stripped, length-capped) and
  passed through the sanitizer before storage (PII in a filename is PII).

**Retention/lifecycle**: disabling a source keeps its blobs (history);
a future hard-delete route (not this phase) is the only deletion path;
backups and encryption-at-rest are the deployment's responsibility and are
stated in ADR 0038 as out of the reference deployment's scope (compose
volume), with the port as the seam.

---

## 4. TASK-0012 — secure file processing

- **Where parsing runs**: never in the API request. Upload finishes at
  `written` (TASK-0011); a `train` job on the worker performs
  `scan → parse → sanitize → chunk → embed → stage → activate`. Parsing
  happens in a **child process** (`multiprocessing` with `spawn`) under
  `resource.setrlimit` (address space, CPU seconds), a wall-clock timeout
  that kills the child, and an output cap; the parent only ever receives
  `str` or a typed `ParseError`. So "train never re-parses" from revision 1
  is withdrawn: **parsing is a train stage**, and the version row stores
  the extracted text once the stage succeeds.
- **Limits (env, fail-closed)**: `KNOWLEDGE_UPLOAD_MAX_BYTES` (25 MiB),
  `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES` (200 MiB, enforced by counting
  ZIP member sizes before extraction and rejecting nested archives),
  `KNOWLEDGE_PARSE_MAX_PAGES` (500), `KNOWLEDGE_PARSE_MAX_CHARS` (2 M),
  `KNOWLEDGE_PARSE_TIMEOUT_S` (60), `KNOWLEDGE_PARSE_MEMORY_MB` (512).
- **Policy**: declared MIME ∈ allow-list; magic bytes must agree; encrypted
  PDFs/DOCX refused (`content_unprocessable: encrypted`); polyglots refused
  when magic and declared type disagree; text encoding detected with a
  bounded detector and re-encoded UTF-8; HTML/XML parsed with entity
  expansion disabled and external entities forbidden; extracted text is
  data only.
- **Malware**: `MalwareScanner` port; adapters `none` (returns `skipped`,
  refused outside dev/test unless `KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY=skip`
  is explicit) and `clamd` (compose profile). Version rows record
  `scan_status`, `scan_engine`, `scan_signature_version`, `scanned_at`;
  a `rescan` job kind is added for signature updates (enqueue-only route,
  admin).
- **Poisoned-content boundary** (narrowed per review, §8.4).

---

## 5. TASK-0013 — file product journey

Upload control (drag/drop + input, keyboard operable), file rows (name,
size, type, scan badge, latest-vs-active version), download (editor+),
storage bar (agent) and Settings › Storage card (workspace, admin/owner),
type/status filters, translated errors. **Preview has two meanings** (per
review): `GET /sources/{sid}/preview?which=latest|active` returns the first
N chars of the chosen version and its version number; the UI labels them
"Latest (not yet live)" and "Active (what the agent uses)" and never shows
one as the other. Headed proofs at 1280/390 with screenshots.

---

## 6. TASK-0014 — URL security kernel

- **One trusted boundary, not a pure check + a separate connect.**
  `SafeHttpFetcher` owns resolution **and** connection: it resolves the
  host with an injected `Resolver`, rejects if **any** candidate address is
  in a forbidden range (loopback, link-local, RFC1918, ULA, multicast,
  metadata 169.254.169.254, `::ffff:` mapped forms, ambiguous numeric
  forms — decimal/octal/hex/short IPv4, IPv6 zone ids), then opens the
  socket **to the approved IP** via an injected `Connector`, keeping the
  original hostname for `Host`, SNI and certificate verification. Ambient
  proxies are disabled (`trust_env=False`). Every redirect hop (max 5) runs
  the whole policy again and must stay within `allowed_domains`. Userinfo
  in URLs is refused; non-default ports allowed only when listed in
  `crawl_config.allowed_ports`; IDNA-encoded hosts normalised; trailing
  dots stripped.
- **No runtime bypass.** Revision 1's env allowlist is withdrawn. The
  success path is proven by **injecting** a resolver that returns a public
  address and a connector that connects to a local test server — the policy
  code path is byte-for-byte the production one; only the two injected
  dependencies differ. The refusal path is proven by the adversarial table
  (≥ 40 cases) and by the real resolver against a loopback decoy.
- **Canonicaliser**: scheme/host lowercase, default ports removed, IDNA,
  percent-encoding normalised, dot-segments resolved, fragment removed,
  query keys sorted with a closed tracking-param deny list, duplicates by
  canonical form. `robots.txt` fetched through the same fetcher, cached per
  host for the sync, evaluated with a fixed `User-Agent`
  (`EnterpriseSupportAgent-Crawler/1.0 (+contact from config)`).
  Sitemap: index recursion depth ≤ 2, compressed sitemaps decompressed
  under the same decompression cap, cross-domain entries dropped unless the
  domain is allowed.
- ADR 0039 (outbound fetch posture). Risk surface `outbound-fetch` is
  `production_impacting: true`.

---

## 7. TASK-0015 — URL snapshot model and synchronisation

**Schema (amendment §12, migration `0011_knowledge_pages`)** — stable identity separated
from immutable content, as the review specified:
- `knowledge_pages(id, source_id, canonical_url, first_seen_at,
  UNIQUE(source_id, canonical_url))` — identity.
- `knowledge_page_versions(id, page_id, fetched_at, http_status,
  content_sha256, content TEXT (sanitized extracted), byte_size)` —
  immutable.
- `knowledge_source_version_pages(source_version_id, page_version_id,
  ordinal)` — membership of an atomic crawl snapshot; a `SourceVersion` for
  a URL source is a **snapshot** and stores no concatenated body.
- `knowledge_chunks` gains `page_version_id` (nullable for text/Q&A/file).
- Retrieval joins chunks → page versions → membership of the **active
  snapshot**; a page absent from the new snapshot is simply not a member
  (no mutation of old rows); tombstoning is membership absence plus
  `knowledge_pages.tombstoned_at` for the UI.
- **Differential reuse**: for each fetched page, if `content_sha256` equals
  the page's version in the active snapshot, the new snapshot **references
  the existing page version** and its chunks are **copied by reference**
  (a membership row; chunks are keyed by `page_version_id`, so nothing is
  re-embedded and nothing is duplicated). Only changed/new pages get new
  page versions and new chunks. Activation flips the source's
  `active_version_id` to the new snapshot by the existing CAS.

**Sync semantics**
- Job kinds `source_sync` (one source) and `agent_sync` (all URL sources of
  an agent — the ADR 0003 rule-4 endpoint `POST /knowledge/sync`, admin);
  both enqueue-only. `sync_due` enqueues sources with `next_sync_at ≤ now()`
  and `schedule_enabled`.
- Per-page failures do **not** fail the snapshot: a page whose fetch fails
  keeps its previous page version in the new snapshot (if any) and is
  reported in `progress.page_failures`; the snapshot fails only if the seed
  fetch fails, `max_pages` are all failures, or the job exceeds its
  wall-clock cap. Retry: 3 attempts with exponential backoff per page;
  global and per-host concurrency from `KNOWLEDGE_CRAWL_CONCURRENCY` /
  `KNOWLEDGE_CRAWL_PER_HOST` (defaults 4 / 1).
- After a failed sync, `next_sync_at` backs off (1 h → 4 h → 24 h) and the
  source shows `last_sync_error` (translated); a succeeded sync resets it.
- Files are **not** re-synced nightly (revision 1's line is withdrawn:
  files do not change externally); `rescan` (malware) is the only
  scheduled file job.

---

## 8. TASK-0016 — corpus management interface

### 8.1 URL source CRUD (contracts amendment §13)
- `POST /knowledge/sources` accepts `source_type: url` with `crawl_config`
  `{seed_urls[] (1..20), sitemap_urls[] (0..5), allowed_domains[] (defaults to
  the seed hosts), path_rules {allow[], deny[]} (deny wins), max_pages
  (1..KNOWLEDGE_CRAWL_MAX_PAGES), max_depth (0..5), allowed_ports[],
  schedule_enabled: bool, schedule_hours: 24|168}`; `respect_robots` is
  **always true** — revision 1's override is withdrawn (the contradiction
  the review found).
- `PUT /knowledge/sources/{sid}` with `crawl_config` **does not** create a
  version; it records `knowledge_source.crawl_config_update` (audit) and
  affects the **next** sync only; current knowledge stays live until a sync
  activates a new snapshot. Response `Source` gains `url: {crawl_config,
  sync_state: {last_synced_at, next_sync_at, last_sync_error, page_count,
  tombstoned_count}} | null`.
- Roles unchanged (editor+ create/edit/sync; admin for agent-wide sync).

### 8.2 Re-enable, and bulk
- **Re-enable is added** (`POST /sources/{sid}/enable`, editor+, audit
  `knowledge_source.enable`; the source returns with **no active version**
  and must be trained again — stated in the UI). This changes the slice-1
  "tombstone only" note into a two-way state and is recorded as amendment
  §13; it is the precondition for any bulk disable.
- Bulk: `POST /knowledge/sources:bulk {ids[] (1..100, deduplicated), action:
  train|disable|enable}` → 200 `{results:[{id, status: queued|disabled|
  enabled|skipped|not_found, job_id?, reason?}]}` in request order; a
  non-member gets the same 404 as for a nonexistent agent; ids outside the
  agent are `not_found` (indistinguishable from nonexistent). Selection is
  **explicit ids only** (the UI selects rows on the current page; "select
  all matching filter" is deferred). Bulk disable requires a typed
  confirmation naming the count.
- `GET /sources` gains `?q=` (title/URL substring, bounded), `source_type`,
  `status`; preview drawer uses §5's latest/active endpoint; for URL
  sources provenance in retrieval preview and the drawer includes
  `page: {canonical_url, page_version_id, fetched_at}` and the snapshot
  version.

### 8.3 Poisoned-content claim (narrowed)
Phase 2 proves: (1) no ingestion-time code execution — parsing runs in a
resource-limited child that returns text only; (2) no active markup or link
execution in the UI — chunk/preview text rendered as text nodes (vitest +
headed); (3) retrieved content crosses no execution port — a static
invariant that `adapters/knowledge/*` and `routes/knowledge.py` import no
execution-capable port (`ToolRegistry`, `AgentRuntime`, `subprocess` outside
the parser sandbox module) — architectural data-flow, not a three-word
grep. The corpus (`tests/fixtures/poison/`) is retained for Phase 3's
prompt-boundary and tool-isolation proofs, where "never changes what the
system does" can actually be claimed.

---

## 9. DEC-04 reconciliation
`kickoff.yaml` says DEC-04 blocks Phase 3, not Phase 2. Phase 2 therefore
completes with the deterministic provider as the recorded development
default and an explicit **Phase 3 entry blocker** entry in `kickoff.yaml`;
revision 1's "resolve or defer inside Phase 2" is withdrawn. Recommendation
to the owner, to decide before TASK-0015 finishes so slice 3's retrieval is
meaningful: reference deployment default = an OpenAI-compatible remote
provider selected by `KNOWLEDGE_EMBEDDING_PROVIDER=openai_compatible` with
base URL + model id from env (covers local servers too), deterministic kept
for tests.

---

## 10. Review items → resolution
| # | Review item | Resolution |
|---|---|---|
| R1 | Durable job ownership/recovery | §2, TASK-0010, leased Postgres worker now. **Differs from the recommendation in one respect:** the inline runner is kept as the dev/test fast path behind an env gate refused outside dev/test, because the whole offline unit suite depends on it; compose runs the worker. |
| R2 | Blob/DB consistency + quota | §3 protocol: reservation row + row-locked quota + temp keys + finalize + reconciler. |
| R3 | Isolated parsing with limits | §4 child process + rlimits + decompression/page/char/time caps; parse is a train stage. |
| R4 | URL page/snapshot schema | §7 pages / page_versions / snapshot membership; chunks keyed by page version; reuse by reference. |
| R5 | URL create/edit contracts | §8.1. |
| R6 | Pinned SSRF, no bypass | §6 injected resolver + connector; allowlist withdrawn. |
| R7 | Storage scopes | §3 agent route (viewer+) and workspace route (admin/owner). |
| R8 | Latest-vs-active preview | §5. **Differs:** one endpoint with `which=`, not two, so the UI cannot show one unlabeled. |
| R9 | Bulk disable | §8.2 re-enable added first; bulk disable kept with typed confirmation and bounded ids. |
| R10 | Raw-file lifecycle/download security | §3 (perms, symlinks, nosniff, attachment, filename policy, reconciler), §4 (scan metadata, rescan). |
| R11 | Crawl semantics | §7 (partial failure, retries, concurrency, backoff, idempotent enqueue, robots always on, files not re-synced). |
| R12 | DEC-04 contradiction | §9. |
| R13 | Smaller milestones | §1 seven gated tasks. |

## 11. Estimates
Seven tasks × (analysis + risk + 3–5 Sonnet dispatches + one re-gate).
Slice-1 calibration: ~10 dispatches / 74 commits for one task; expect
~30 dispatches and ~180 commits for the seven, plus the fix 16 batch.

## 12. Launch
`docs/phase2-slice2-launch-prompt.md` — first task is now **TASK-0010**
(durable jobs), then 0011 → 0016 in order. Expect stale-gate findings at
session start (docs commits after the clean re-gate); TASK-0010's endgame
re-gates everything once.
