// Shared shapes for the Application API boundary.
// Field names mirror `.harness/product_build_memory.md` §5 exactly — do not rename.

export interface ApiErrorEnvelope {
  code: string;
  message: string;
  request_id: string;
  details?: Record<string, unknown>;
}

export class ApiError extends Error {
  code: string;
  requestId: string;
  details?: Record<string, unknown>;
  status: number;

  constructor(envelope: ApiErrorEnvelope, status: number) {
    super(envelope.message);
    this.name = "ApiError";
    this.code = envelope.code;
    this.requestId = envelope.request_id;
    this.details = envelope.details;
    this.status = status;
  }
}

/** Thrown when the API could not be reached at all (no HTTP response, e.g. DNS/connection failure). */
export class ApiUnreachableError extends Error {
  constructor(cause: unknown) {
    super("The Enterprise Customer Support Agent API could not be reached.");
    this.name = "ApiUnreachableError";
    this.cause = cause;
  }
}

export type AgentConfigStatus = "draft" | "published" | "archived";

export interface Agent {
  id: string;
  workspace_id: string;
  name: string;
  status: AgentConfigStatus;
  // Phase 1 additions (docs/specs/phase1-contracts.md §6): production reads
  // active_version_id, never the draft — this is what "no effect until published" means.
  active_version_id: string | null;
  active_version_number: number | null;
  created_at: string;
  updated_at: string;
}

// Phase 1 §6 amendment (docs/specs/phase1-contracts.md §6.1): `total` is only present on
// the wire when the request supplied `limit`/`offset` — the no-params response stays
// `{agents}` alone, so it is typed optional rather than lying about the unpaginated shape.
export interface PaginatedAgents {
  agents: Agent[];
  total?: number;
}

// Mirrors agent_config_versions (phase1-contracts.md §4) exactly — field names are the wire
// shape, not a frontend convenience shape. Do not rename to camelCase or restructure
// model fields; `model_id` is resolved through config/env on the backend, never a literal.
export interface AgentConfigVersion {
  id: string;
  workspace_id: string;
  agent_id: string;
  version_number: number;
  status: AgentConfigStatus;
  instructions: string;
  model_id: string;
  temperature: number;
  guardrails: Record<string, unknown>;
  created_by: string;
  created_at: string;
  published_at: string | null;
}

export interface UserRecord {
  id: string;
  email: string;
}

export type WorkspaceRole = "viewer" | "editor" | "admin" | "owner";

export interface WorkspaceMembership {
  id: string;
  name: string;
  role: WorkspaceRole;
}

export interface AuthMeResponse {
  user: UserRecord;
  workspaces: WorkspaceMembership[];
}

// GET .../config/draft's `defaults` (docs/specs/phase1-contracts.md §6): the backend-supplied
// starting point for a not-yet-materialized draft. The frontend renders `config ?? defaults`
// and never invents these values itself — model_id in particular is resolved server-side from
// DEFAULT_AGENT_MODEL_ID, never a frontend literal.
export interface DraftConfigDefaults {
  instructions: string;
  model_id: string;
  temperature: number;
  guardrails: Record<string, unknown>;
}

export interface AgentConfigVersionSummary {
  id: string;
  version_number: number;
  status: AgentConfigStatus;
  created_at: string;
  published_at: string | null;
}

// --- Knowledge (docs/specs/phase2-contracts.md §1/§6) ------------------------------------
// Field names mirror the frozen wire shapes in §6 exactly (src/enterprise_support_agent/api/
// routes/knowledge.py's `_serialize_*` functions) — do not rename or restructure.

// TASK-0011 §12.1: source_type CHECK widened to include "file" — a source backed by an
// uploaded blob (contracts §12.3). TASK-0016 §16 widens it again to "url" — a source crawled
// from a website (0011's CHECK constraint already carries this value at the database level,
// per TASK-0015's migration; this union catching up is TASK-0016.4's own commit). Widening
// this exhaustive union is a typecheck break in two Record<KnowledgeSourceType, ...> lookups
// outside this subtask's owned_paths (knowledge-source-display.ts, knowledge-file-filters.ts)
// — carved out by orchestrator ruling (TASK-0016.4 finding #1); see those files' own comments.
export type KnowledgeSourceType = "text" | "qa" | "file" | "url";

// TASK-0011 §12.1/§12.3: the ledger row's blob lifecycle. Upload's own path only ever reaches
// "finalized" or never persists a version at all (a refusal releases before any version row
// exists); "reserved"/"written"/"orphaned"/"deleted" are states the reconciler (§12.4) can leave
// a row in, visible here for completeness even though a Source's `file` block is only ever
// populated once a version row exists (which requires the upload to have reached finalize).
export type BlobState = "reserved" | "written" | "finalized" | "orphaned" | "deleted";

export type ScanStatus = "pending" | "clean" | "flagged" | "skipped";

// TASK-0011 §12.1 "`Source` JSON gains `file: {name, mime_type, byte_size, scan_status,
// blob_state} | null`". TASK-0012 §13.1 adds `scan_engine`, `scan_signature_version`, and
// `scanned_at` — all null until a scan (or rescan) has actually run. Field names mirror
// `_serialize_file` in src/enterprise_support_agent/api/routes/knowledge.py exactly — do not
// rename or restructure.
export interface FileSourceSummary {
  name: string;
  mime_type: string;
  byte_size: number;
  scan_status: ScanStatus;
  blob_state: BlobState;
  scan_engine: string | null;
  scan_signature_version: string | null;
  scanned_at: string | null;
}

// Derived server-side, never stored (§6): disabled > active > failed > staged > empty.
export type KnowledgeSourceStatus = "empty" | "staged" | "active" | "failed" | "disabled";

export type SourceVersionStatus = "staged" | "active" | "superseded" | "failed";

// §11.1/§11.4: `superseded` widens the terminal set — a queued job is marked superseded when
// a new train supersedes it (never lost, never left polling forever).
export type IngestionJobStatus = "queued" | "running" | "succeeded" | "failed" | "superseded";

export interface QAPair {
  question: string;
  answer: string;
}

export interface ActiveVersionSummary {
  id: string;
  version: number;
  content_sha256: string;
  created_at: string;
}

export interface LatestVersionSummary {
  id: string;
  version: number;
  content_sha256: string;
  status: SourceVersionStatus;
  created_at: string;
}

export interface LatestJobSummary {
  id: string;
  status: IngestionJobStatus;
  error: string | null;
  finished_at: string | null;
}

// --- URL source journey (docs/specs/phase2-contracts.md §16, TASK-0016) -------------------
// Frozen verbatim in the subtask overview §4c. `crawl_config`'s `path_rules` is ONE wire
// object for TWO dataclass fields on the backend (`path_allow`/`path_deny`) — `to_json` in
// `knowledge/crawl_config.py` documents this; do not split it back into two top-level arrays.
export interface CrawlConfig {
  seed_urls: string[];
  sitemap_urls: string[];
  allowed_domains: string[];
  path_rules: { allow: string[]; deny: string[] };
  max_pages: number;
  max_depth: number;
  allowed_ports: number[];
  schedule_enabled: boolean;
  schedule_hours: 24 | 168;
}

// `_serialize_sync_state` in `api/routes/knowledge.py`: `last_synced_at` is DERIVED from the
// active version's own `created_at` (there is no such column on `SourceSyncStateRow`), `null`
// before the first sync. `page_count`/`tombstoned_count` are independent numbers over
// different tables on purpose (§15.4) — never derive one from the other in display code.
export interface SyncState {
  last_synced_at: string | null;
  next_sync_at: string | null;
  last_sync_error: string | null;
  page_count: number;
  tombstoned_count: number;
}

// §15.8's `progress.page_failures` shape, exactly. `error_kind` is a member of the closed
// vocabulary `CRAWL_FAILURE_KINDS`; NEVER a raw exception string or a resolved IP address.
export interface PageFailure {
  canonical_url: string;
  error_kind: string;
  http_status: number | null;
}

export type BulkAction = "train" | "disable" | "enable";

export interface BulkResultRow {
  id: string;
  status: "queued" | "disabled" | "enabled" | "skipped" | "not_found";
  job_id?: string;
  reason?: string;
}

export interface SourceListFilters {
  q?: string;
  source_type?: "text" | "qa" | "file" | "url";
  status?: "active" | "disabled" | "never_trained";
}

export interface KnowledgeSource {
  id: string;
  agent_id: string;
  source_type: KnowledgeSourceType;
  title: string;
  status: KnowledgeSourceStatus;
  active_version: ActiveVersionSummary | null;
  latest_version: LatestVersionSummary | null;
  latest_job: LatestJobSummary | null;
  // TASK-0011 §12.1: null for source_type "text"|"qa"; populated once a file source has a
  // version row (i.e. always non-null once source_type is "file" — the upload route never
  // persists a version until finalize).
  file: FileSourceSummary | null;
  // TASK-0016 §16.2: `null` for text/qa/file (the wire ALWAYS carries this key — an absent
  // key, or an empty/default-filled crawl_config on a non-url source, would suggest crawl
  // settings that can never take effect; same shape `file` above is already serialized in).
  // Typed optional here (not just nullable) per this repo's rule for adding a field to a
  // type imported everywhere: existing fixtures that predate TASK-0016 (e.g.
  // knowledge-source-display.test.ts, knowledge-file-filters.test.ts — unowned by this
  // subtask) build a KnowledgeSource literal with no `url` key at all, and requiring the key
  // would be a typecheck break in files this subtask may not edit.
  url?: { crawl_config: CrawlConfig; sync_state: SyncState } | null;
  disabled_at: string | null;
  created_at: string;
  updated_at: string;
}

// GET .../sources/{sid} only echoes `content`/`qa` on the LATEST version (§6) — every other
// version in the list is the metadata-only shape, hence both fields are optional here rather
// than a separate type: a caller that reads `.content` off a non-latest version gets
// `undefined`, not a fabricated empty string.
export interface KnowledgeSourceVersion {
  id: string;
  version: number;
  content_sha256: string;
  status: SourceVersionStatus;
  created_at: string;
  content?: string;
  qa?: QAPair[] | null;
}

export interface IngestionJob {
  id: string;
  source_id: string;
  source_version_id: string;
  status: IngestionJobStatus;
  error: string | null;
  // TASK-0012 (d) follow-up: the closed-set failure kind (e.g.
  // "content_encrypted", "malware_flagged") -- null on a
  // queued/running/succeeded job, same as `error`.
  failure_kind: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  // TASK-0016 §15.8: `progress.page_failures` on the job row (`repository.py`'s
  // `IngestionJobRow.progress`, TASK-0015). Optional because `_serialize_job`
  // (`api/routes/knowledge.py:448`) does not currently put `progress` on the wire at all —
  // reported to the orchestrator (TASK-0016.4 finding #3). `PageFailuresList` renders nothing
  // when this key, or `page_failures` within it, is absent — never a fabricated empty state.
  progress?: { page_failures?: PageFailure[] };
}

export interface RetrievalChunkSource {
  id: string;
  title: string | null;
  source_type: KnowledgeSourceType | null;
  version_id: string;
  version: number | null;
}

// TASK-0016 §16.3/§4c: set by `api/routes/knowledge.py` only when `page_version_id`,
// `page_canonical_url` and `page_fetched_at` are ALL non-None on the retrieved chunk row — a
// text/qa/file chunk carries no `page` key at all (absence, never `null`). `.4`'s "required
// deliverable" is exactly this: TASK-0015 `.8` found the backend already emitting this and the
// frontend discarding it (no field on this type, no render in RetrievalPreviewPanel.tsx).
export interface PageProvenance {
  canonical_url: string;
  page_version_id: string;
  fetched_at: string;
}

export interface RetrievalChunk {
  chunk_id: string;
  text: string;
  score: number;
  source: RetrievalChunkSource;
  page?: PageProvenance;
}

// §6.1: mirrors PaginatedAgents' shape amendment — `total` only appears when the request
// supplied `limit`/`offset`.
export interface PaginatedSources {
  sources: KnowledgeSource[];
  total?: number;
}

// --- File product journey (docs/specs/phase2-contracts.md §17, TASK-0013) -----------------
// Field names mirror the wire shapes in §17.1/§12.7 exactly (`preview_source_version`,
// `agent_storage`, `workspace_storage` in src/enterprise_support_agent/api/routes/
// knowledge.py and v1.py) — do not rename or restructure.

// §17.1: the response of GET .../sources/{sid}/preview?which=latest|active. `text` is capped
// at KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS; `char_count` is the length of the FULL stored text;
// `truncated` is `char_count > <that cap>`.
export interface SourceVersionPreview {
  which: "latest" | "active";
  version: number;
  version_id: string;
  text: string;
  truncated: boolean;
  char_count: number;
}

// §12.7 agent scope: GET .../knowledge/storage — this agent, finalized rows only.
export interface AgentStorageSummary {
  finalized_bytes: number;
  version_count: number;
}

// §12.7 workspace scope's `by_agent` entries.
export interface WorkspaceAgentStorage {
  agent_id: string;
  finalized_bytes: number;
  version_count: number;
}

// §12.7 workspace scope: GET /api/v1/workspaces/{ws}/storage. `used_bytes` includes live
// reservations (labelled separately from `finalized_bytes`, "stored files" in the UI).
export interface WorkspaceStorageSummary {
  used_bytes: number;
  quota_bytes: number;
  finalized_bytes: number;
  by_agent: WorkspaceAgentStorage[];
}
