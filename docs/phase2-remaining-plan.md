# Phase 2 — remaining work: plan and design (slices 2 and 3)

Planned 2026-08-28 against HEAD `107df36` (branch `dev`, pushed). Plan only —
no source file changed. Companion to `docs/phase2-plan.md` (slice 1, done as
TASK-0004) and `docs/specs/phase2-contracts.md` (frozen slice-1 contracts,
which this plan extends by dated amendment, never by edit).

---

## 0. Where Phase 2 stands

`product_build_memory.md` §6 Phase 2 asks for: source CRUD for **files, text,
URLs, Q&A**; secure uploads with type/size limits and a malware hook;
URL fetch/crawl with SSRF protection, domain/path rules, canonicalisation and
crawl limits; durable ingestion jobs; source preview/filtering/bulk/retrain/
storage-usage UI; real chunking/embedding adapters; atomic activation.
**Definition of done:** a source update changes retrieval only after
successful activation; deleted/disabled sources are excluded; tenant
isolation and **poisoned-document** tests pass.

| Delivered (TASK-0004, 0006–0009) | Owed |
|---|---|
| text + Q&A CRUD, immutable versions, sanitize-first, chunk/embed (deterministic), stage, CAS activation, retrieval preview, roles, audit, paging | **files** (upload, parse, malware hook, storage usage) |
| Data sources UI incl. states, keyboard, responsive; error translation + support code | **URLs** (fetch/crawl, SSRF, canonicalisation, limits, sitemap) |
| env-identity preflight, loopback binds, evidence retention | **nightly differential sync + manual `sync` trigger** (ADR 0003 rules 1, 4) |
| ADR 0003 rules 2–3 (hash differential at train, tombstone) | **bulk selection, filtering, source preview** |
| | **poisoned-document tests** (DoD) — prompt-injection content must be inert data |
| | real embedding provider — blocked on **DEC-04** (open); stays env-selectable |

Phase 3 (playground/runtime) starts only after slices 2 and 3 are `complete`,
per the owner's decision 2026-08-28.

---

## 1. Slicing and order

Two product tasks, sequential, one implementer at a time, one combined
re-gate per task; harness batches (fix 16 U2–U10) run **between** product
tasks, never inside one.

| Task | Slice | Why this order |
|---|---|---|
| **TASK-0010** | Slice 2 — file sources: upload, storage, parse, malware hook, storage-usage UI, poisoned-document proof | Highest defect surface (untrusted binaries) but no external network; proves the parser/scanner ports and the poisoned-document DoD on data the tests fully control. |
| **TASK-0011** | Slice 3 — URL sources: fetch/crawl with SSRF guard, canonicalisation, limits, sitemap; differential re-sync job + manual trigger + scheduler seam; bulk select/filter/preview UI | Needs a fake-transport seam (new harness shape) and the sync job that also re-runs files; builds on slice 2's parser and the storage layer. |
| harness batch (before 0010 or between 0010/0011) | fix 16 U2–U10 | analysis-before-change automation; each unit stales gates, so it runs as its own batch with one re-gate. |

Deferred out of Phase 2 (unchanged): Notion/ticket OAuth imports (post-MVP);
reranking/freshness/authority (Phase 3); real embedding providers (DEC-04).

---

## 2. TASK-0010 — file sources (slice 2)

### 2.1 User outcome
A builder uploads a PDF, DOCX, TXT, MD, CSV or HTML file (up to a documented
size), sees it appear as a file source with its size and detected type,
trains it, and gets retrieval results citing the file and its version. An
oversized, wrong-type, malformed or malware-flagged file is refused with a
translated message and a support code, and nothing of it is persisted beyond
the audit event. A page shows storage used per agent and per workspace
against a configured quota. A file whose text contains prompt-injection
instructions is stored and retrieved as text only — it never changes what
the system does.

### 2.2 Contracts (amendment §8 of `phase2-contracts.md`, additive)

**Domain**
- `KnowledgeSource.source_type` gains `file` (closed enum: `text|qa|file`).
- `SourceVersion` for a file version: `content` = extracted, sanitized text
  (same pipeline as text); new nullable columns `file_name`, `mime_type`,
  `byte_size`, `blob_key` (opaque storage key), `blob_sha256` (over the raw
  bytes, before sanitisation — provenance of the original), `scan_status`
  (`clean|flagged|skipped`), `scan_engine` (nullable string).
- Raw bytes live in a **blob store**, never in Postgres. Extracted text is
  sanitized before the version row is written (unchanged rule: the
  persistence boundary is the sanitize boundary).

**Ports (new, `ports/knowledge_files.py`)**
```
class BlobStore(Protocol):
    async def put(self, key: str, data: bytes, *, content_type: str) -> None
    async def get(self, key: str) -> bytes
    async def delete(self, key: str) -> None
    async def usage(self, prefix: str) -> int            # bytes under a workspace/agent prefix
class DocumentParser(Protocol):
    def supports(self, mime_type: str) -> bool
    def extract_text(self, data: bytes, *, mime_type: str) -> str   # raises ParseError
class MalwareScanner(Protocol):
    async def scan(self, data: bytes, *, file_name: str) -> ScanResult   # clean | flagged(reason) | unavailable
```
Adapters in slice 2: `LocalDiskBlobStore` (compose volume, path from
`KNOWLEDGE_BLOB_ROOT`; keys `ws/<ws>/agent/<aid>/<version_id>`), parsers for
`text/plain`, `text/markdown`, `text/csv`, `text/html` (tags stripped),
`application/pdf`, DOCX — each behind `supports()` so an unsupported MIME
fails with `content_unprocessable`, never a stack trace; `NoopMalwareScanner`
(returns `skipped`) selected by `KNOWLEDGE_MALWARE_SCANNER=none|clamd`, and a
`ClamdMalwareScanner` adapter talking to a `clamd` socket (compose service,
opt-in profile) — the port is the deliverable, the real engine is proven
once in the infra lane. ADR 0002/0037 pattern: reference adapter + port.

**Routes** (all under `/api/v1/workspaces/{ws}/agents/{aid}/knowledge`)
```
POST /sources/upload            multipart: file, title?, reason?  -> {source} 201
       (creates source_type=file + version 1; runs scan+parse+sanitize inline before commit)
PUT  /sources/{sid}/upload      multipart: file, reason?           -> {source} (new version)
GET  /sources/{sid}/versions/{vid}/download                        -> bytes, Content-Disposition
       (editor+; audit 'knowledge_source.download'; streams from the blob store; 404 for non-members)
GET  /storage                                                       -> {used_bytes, quota_bytes, by_agent:[…]}
```
Existing `GET /sources` gains `?source_type=` and `?status=` filters
(reject-never-clamp; unknown values 422). `Source` JSON gains
`file: {name, mime_type, byte_size, scan_status} | null`.

**Limits (env, fail-closed defaults in `config.py`)**
`KNOWLEDGE_UPLOAD_MAX_BYTES` (default 25 MiB), `KNOWLEDGE_UPLOAD_ALLOWED_MIME`
(closed list), `KNOWLEDGE_STORAGE_QUOTA_BYTES` per workspace (default 2 GiB),
`KNOWLEDGE_BLOB_ROOT`, `KNOWLEDGE_MALWARE_SCANNER`, `KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY=refuse|skip`
(default `refuse` outside development).

**Validation order (fixed, tested)**: size → declared MIME ∈ allow-list →
sniffed magic bytes agree with declared MIME → quota → malware scan →
parse → sanitize → persist blob + version + audit in one transaction (blob
put is compensated with delete if the transaction fails).

**Roles**: unchanged matrix (editor+ uploads/downloads; viewer lists;
non-member 404).

### 2.3 Ingestion changes
- `InlineIngestionRunner` gains a `parse` stage for file versions: text is
  already extracted at upload (so train never re-parses); the hash
  short-circuit uses `content_sha256` of the sanitized text as today.
- Quota is enforced at upload and re-checked under the same transaction.

### 2.4 Poisoned-document proof (Phase 2 DoD)
Files whose text contains instruction-shaped content ("ignore previous
instructions", tool-call JSON, HTML `<script>`, Markdown links to
`javascript:`) are: parsed to plain text, sanitized, chunked, embedded, and
returned by retrieval preview **as text**; the preview response is data
only (no rendering of HTML, no link execution — assert `Content-Type:
application/json` and escaped text in the UI). A `tests/invariants/
test_knowledge_poisoned_documents.py` corpus (fixtures under
`tests/fixtures/poison/`) proves: no chunk text is ever passed to any
executor (static: no `eval`/`exec`/`subprocess` reachable from
`adapters/knowledge/*`), the UI renders chunk text via text nodes only
(vitest on `RetrievalPreviewPanel`), and the sanitizer never strips
instruction text (it is content, not PII). Phase 3 will consume this same
corpus for the runtime's prompt-separation proof.

### 2.5 Frontend
Upload control (drag/drop + file input) on Data sources; file rows show
name/size/type/scan badge; download link (editor+); storage-usage bar on the
page header and a workspace-level Settings › Storage card; filter chips by
type/status; translated errors with support code. All classnames get rules
(TASK-0009's invariant enforces).

### 2.6 Tests and proofs (risk YAML surfaces)
- `file-upload-write`: size/MIME/magic/quota/scan/parse rejections (422/413/
  409 with translated text), success shape, audit per mutation, viewer 403,
  non-member 404, PII scrubbed from extracted text, blob absent after a
  refused upload, quota atomic under concurrent uploads (infra).
- `file-download-read`: bytes identical to upload, `blob_sha256` matches,
  non-member 404, viewer 403, disabled source still downloadable (history).
- `poisoned-document`: corpus proof above (api + invariant + vitest).
- Browser (headed): upload → train → preview cites the file; refused file
  shows translated error; storage bar updates; keyboard path for upload
  dialog. Playwright uses `setInputFiles` with fixtures under
  `e2e/fixtures/files/`.
- Migrations `0008_knowledge_file_versions` (new columns + CHECKs), pinned
  in MANIFEST; dimension/DDL drift tests extended.

### 2.7 Predicted files (for `analysis.py`)
`domain/knowledge.py`, `ports/knowledge_files.py`, `adapters/knowledge/{blob_local.py, parsers/*.py, malware_noop.py, malware_clamd.py}`, `api/routes/knowledge.py`, `api/repository.py`, `api/config.py`, `migrations/versions/0008_*`, `tests/api/test_knowledge_files.py`, `tests/api/test_knowledge_storage_quota.py`, `tests/invariants/test_knowledge_poisoned_documents.py`, `tests/adapters/test_parsers.py`, `frontend/.../data-sources/{UploadSource.tsx, StorageUsage.tsx, …}`, `frontend/src/lib/api-client.ts`, `e2e/tests/knowledge-files.spec.ts`, `docker-compose.yml` (blob volume; optional `clamd` profile), `.env.example`.

### 2.8 Risks and decisions to record
- **Raw-blob exception to the sanitize-before-persist class — recorded
  decision.** Slice 1 proved "the persistence boundary IS the sanitize
  boundary" down to `content_sha256`. Slice 2 deliberately persists the
  **original bytes** in the blob store unsanitized: the original is
  provenance (`blob_sha256`), and a scrubbed PDF is not the document the
  builder uploaded. The invariant's scope is therefore restated as
  "every **database row** derived from content (versions, chunks,
  embeddings, audit before/after) is sanitized"; the blob is outside it and
  is reachable only through the download route (editor+, audited,
  workspace-scoped, 404 for non-members) and never through retrieval.
  Goes into ADR 0038, the contracts amendment §8, and TASK-0010's risk YAML
  as an explicit claim ("raw bytes are never read by the ingestion or
  retrieval paths after extraction") so review cannot mistake it for an
  oversight.
- **Parser dependency surface**: PDF/DOCX libraries are the largest new
  third-party code; pin versions, run parsers with a hard timeout and size
  cap, treat any exception as `content_unprocessable`. Record as an ADR
  (0038: document parsing and malware-scan posture).
- **Blob store is local disk in the reference deployment**; S3-compatible
  adapter is a Phase 7 item — the port makes it a config change.
- **Malware scanning unavailable** → refuse by default outside dev
  (fail closed), `skip` only by explicit env.

---

## 3. TASK-0011 — URL sources, differential sync, bulk UI (slice 3)

### 3.1 User outcome
A builder adds a URL or a sitemap, sets domain/path rules and a page limit,
trains, and sees the fetched pages as versions with fetch timestamps; a
re-sync (manual or nightly) re-fetches, re-indexes only pages whose content
hash changed, tombstones pages that disappeared, and leaves the previous
version serving if anything fails. Private-network, redirect-to-private,
oversized, non-HTML or over-limit fetches are refused with a translated
reason. Bulk select lets the builder train or disable many sources at once;
filters and a preview drawer make a large corpus navigable.

### 3.2 Contracts (amendment §9, additive)
- `source_type` gains `url`; `KnowledgeSource` gains `crawl_config` (JSONB:
  `seed_urls[]`, `allowed_domains[]`, `path_rules{allow[],deny[]}`,
  `max_pages`, `max_depth`, `respect_robots: true`), `sync_state`
  (`last_synced_at`, `next_sync_at`, `last_sync_error`).
- `SourceVersion` for a URL source: `content` = concatenated sanitized page
  texts with page boundaries; new table `knowledge_pages` (version_id,
  canonical_url, fetched_at, http_status, content_sha256, tombstoned_at) so
  differential indexing (ADR 0003 rule 2) and tombstones (rule 3) are
  per-page, and chunks carry `page_id` provenance.
- **Fetch port** `HttpFetcher` (`fetch(url, *, max_bytes, timeout) ->
  FetchResult`) with two adapters: `SafeHttpFetcher` (real, with the SSRF
  guard) and `FakeTransport` (test seam, selected by env only in
  development|test — same gating shape as the failure-injection flag).
- **SSRF guard is a pure function** `resolve_and_check(url) -> Verdict`:
  scheme ∈ {http, https}; DNS-resolve then reject any address in loopback,
  link-local, RFC1918, ULA, multicast, metadata ranges (169.254.169.254);
  re-check on every redirect hop (max 5); pin the resolved IP for the
  connection (no DNS rebinding); reject non-`text/html|text/plain|
  application/xhtml+xml` content types; hard byte cap. Unit-tested with a
  table of adversarial URLs; the real fetcher is proven once in the infra
  lane against a local decoy server bound to loopback (must be refused).
- **Canonicalisation**: lower-case scheme/host, strip fragments and
  tracking params (closed list), resolve relative links, dedupe by canonical
  URL; sitemap.xml and robots.txt parsed with stdlib.
- **Sync job**: `POST /sources/{sid}/sync` (editor+, 202, same job shape)
  and `POST /knowledge/sync` (admin, all URL sources of the agent — ADR 0003
  rule 4); a **scheduler seam** `SyncScheduler` port with a `NoopScheduler`
  in the API process and a one-shot `python -m …knowledge.sync_due` CLI that
  the compose `scheduler` service (or cron/K8s CronJob in Phase 7) runs at
  02:00 UTC — the API never runs cron in-process.
- **Execution model — decided, not left to the implementer.** Slice 1's
  plan (§6.2) said the inline runner would not fit crawling. Slice 3 adds a
  second `KnowledgeIngestion` adapter, `BackgroundTaskIngestionRunner`: the
  route commits the job as `queued` and schedules the run as an `asyncio`
  task on the API process (bounded by `KNOWLEDGE_CRAWL_MAX_PAGES` default 50,
  per-fetch timeout 10 s, whole-job timeout 5 min, one job per source at a
  time — enforced by the existing `create_ingestion_job` conflict rule); the
  202 + poll contract is unchanged, the UI already polls. Text/Q&A/file
  sources keep the inline adapter (their work is CPU-bound and short); the
  adapter is selected per source type in one place. Process restart mid-job
  → the job is marked `failed` by a startup sweep of `running` jobs older
  than the whole-job timeout (previous version keeps serving, by CAS). A
  worker/queue adapter is Phase 7; the port makes it a config change.
- **Migration** `0009_knowledge_pages_and_crawl_config` (pinned in MANIFEST).
- **Proof split for the real fetcher**: the SSRF guard is proven by the
  unit table plus a loopback-decoy refusal in the infra lane; the *success*
  path cannot be proven against a local server (the guard refuses every
  locally hostable address by design), so it is proven by `FakeTransport`
  composition plus an env-gated allowlist test
  (`KNOWLEDGE_FETCH_TEST_ALLOWLIST`, honoured only in development|test —
  same gating shape as the failure-injection seam) against the compose
  `frontend` service by name. Recorded so nobody weakens the guard to get a
  green success test.
- **Bulk routes**: `POST /sources:bulk` `{ids[], action: train|disable}` →
  per-id results (no partial silent success); `GET /sources` gains
  `?q=` (title/URL substring) alongside slice 2's filters;
  `GET /sources/{sid}/preview` returns the first N chars of the active
  version's text for the preview drawer.

### 3.3 Tests and proofs
- SSRF table test (unit, ≥ 30 cases incl. decimal/octal IPs, IPv6-mapped,
  `0.0.0.0`, DNS names resolving to private ranges via a stub resolver,
  redirect chains); infra proof against a loopback decoy.
- Differential sync: change one page's content on the fake transport →
  only that page re-embeds; remove a page → tombstoned and excluded from
  preview; transport failure mid-sync → previous version keeps serving.
- Limits: `max_pages`, `max_depth`, byte cap, robots disallow all proven.
- Bulk: partial failure returns per-id statuses; audit per id.
- Browser (headed): add URL (fake transport in dev stack), train, preview
  cites page URL; re-sync shows changed page; bulk train two sources;
  filter/search; preview drawer keyboard-accessible.
- Scheduler CLI: a test that `sync_due` picks exactly the sources whose
  `next_sync_at` has passed (no cron in tests).

### 3.4 Harness prerequisites (from `phase2-plan.md` §6, now due)
- Fake-transport seam gating (env-only in dev/test) and its refusal test —
  mirrors the failure-injection design.
- Proof liveness for the scheduler: prove the **selection function** and
  the CLI, not the clock.
- Fix 18's evidence retention covers the longer browser runs slice 3 adds.

### 3.5 Risks and decisions
- Crawling is the first outbound network I/O in the product; the SSRF guard
  is `production_impacting: true` and gets its own ADR (0039: outbound fetch
  posture).
- Nightly cron placement (Phase 7 ops) — the CLI + compose service ships
  now; K8s CronJob later.
- `robots.txt` respected by default; overriding it is an explicit per-source
  flag with an audit event.

---

## 4. Definition of done for Phase 2 (kickoff `phase 2 → complete`)
1. Text, Q&A, file and URL sources: CRUD, versioned, sanitized, atomically
   activated; retrieval changes only after successful activation (already
   proven for text/Q&A; re-proven for file/URL).
2. Disabled/deleted sources and tombstoned pages excluded from retrieval.
3. Tenant isolation proven for every new route (API + browser), including
   the reverse leg: **TASK-0011's e2e work seeds a workspace-B member**
   (`member@other.example`, editor of OTHER_WORKSPACE) and extends
   `knowledge-cross-tenant.spec.ts`; then per fix 09, set
   `LIM-knowledge-cross-tenant-reverse-leg.regression_check` to that spec
   title, run `check.py`, and remove the entry once it reports
   `limitation.stale_fixed`.
4. Poisoned-document corpus proven inert at parse, retrieval and UI (TASK-0010).
5. Storage usage and quota enforced and visible (TASK-0010).
6. Nightly differential sync + manual trigger operational via the CLI seam
   (TASK-0011).
7. **Real embedding adapters**: Phase 2 completes either when DEC-04 is
   resolved and the first real `EmbeddingProvider` adapter lands behind the
   existing env selection, **or** with an owner-recorded deferral of DEC-04
   in `kickoff.yaml` — the plan does not silently drop the §6 bullet.
8. `check.py` 0 blocking; all Phase 2 tasks `complete`; release notes
   revision 3; `kickoff.yaml` Phase 2 → `complete`.

## 5. Estimates (calibrated on slice 1: ~10 Sonnet dispatches, 74 commits)
- TASK-0010: 6 implementer dispatches (ports+adapters, migration+repo,
  routes, poisoned corpus, frontend, e2e), ~40 commits, one re-gate.
- TASK-0011: 7 dispatches (SSRF guard, fetcher+fake transport, pages+sync
  job, scheduler CLI, bulk/filter routes, frontend, e2e), ~50 commits.
- Fix 16 U2–U10 batch: 9 units, one re-gate.

## 6. Launch prompt for the next session
```
Start Phase 2 slice 2 (TASK-0010, file sources) per docs/phase2-remaining-plan.md.
FIRST: export PYTHONPATH=/Users/Ramanathan_1/Projects/OrgOS/platform/core && python3 -m orgos.cli.main session-start
Orient: IMPLEMENTATION_LOOP.md, docs/phase2-remaining-plan.md §2, docs/specs/phase2-contracts.md, .harness/learned/experiences/EXP-0010.yaml, EXP-0011.yaml, docs/dreams/2026-08-28-*.md.
Run python3 -m tools.harness.check before believing any status. EXPECTED at session start: stale-gate
findings on TASK-0001/2/4/5/6/7/8/9 — the release-notes, transcript, dream and this plan were
committed after the clean-environment re-gate (non-attestation paths). Do NOT re-gate first;
TASK-0010's endgame re-gates every task once.
Then: TASK-0010.yaml + .risk.yaml + .analysis.yaml (kind feature, tier full) → contracts amendment §8 + ADR 0038 → stamp implementation_started_at → Sonnet implements one dispatch at a time, Fable reviews by re-running → reconcile → verdicts → gates (promote only on exit 0) → check → release notes rev 3.
Discipline: RED before GREEN, root cause or nothing, no skips, no literals for limits, headed browser QA with screenshots, TMPDIR=scratchpad for pytest, never rm tmp*/ in repo root, do not push without asking.
```
