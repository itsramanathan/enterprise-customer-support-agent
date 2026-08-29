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
// uploaded blob (contracts §12.3). URL is a later amendment, not this one.
export type KnowledgeSourceType = "text" | "qa" | "file";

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
}

export interface RetrievalChunkSource {
  id: string;
  title: string | null;
  source_type: KnowledgeSourceType | null;
  version_id: string;
  version: number | null;
}

export interface RetrievalChunk {
  chunk_id: string;
  text: string;
  score: number;
  source: RetrievalChunkSource;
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
