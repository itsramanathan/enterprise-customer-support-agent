import {
  BlobState,
  FileSourceSummary,
  IngestionJob,
  IngestionJobStatus,
  KnowledgeSource,
  KnowledgeSourceStatus,
  KnowledgeSourceType,
  ScanStatus,
} from "./types";

/**
 * Renders the already-derived `Source.status` (docs/specs/phase2-contracts.md §6: "derived,
 * never stored") as a label/tone pair. This module never re-derives status from
 * disabled_at/active_version_id/latest_job itself — that decision belongs to the backend
 * (`derive_source_status`), single source of truth.
 */
export type StatusTone = "neutral" | "info" | "success" | "danger";

const STATUS_DISPLAY: Record<KnowledgeSourceStatus, { label: string; tone: StatusTone }> = {
  empty: { label: "Empty", tone: "neutral" },
  staged: { label: "Staged", tone: "info" },
  active: { label: "Active", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  disabled: { label: "Disabled", tone: "neutral" },
};

export function describeSourceStatus(status: KnowledgeSourceStatus): { label: string; tone: StatusTone } {
  return STATUS_DISPLAY[status];
}

// TASK-0013: SourceCard's type badge predated the "file" source_type (TASK-0011 §12.1) and
// used a two-way `=== "text" ? "Text" : "Q&A"` ternary that silently mislabelled a file source
// as "Q&A" — caught by opening the Data sources page in a browser with an uploaded file source
// (EXP-0002: green gates are not evidence). Explicit Record lookup, same rule as
// STATUS_DISPLAY/SCAN_BADGE: a future source_type addition fails a lookup instead of silently
// mislabelling.
const SOURCE_TYPE_WORD: Record<KnowledgeSourceType, string> = {
  text: "Text",
  qa: "Q&A",
  file: "File",
  // TASK-0016.4 carve-out (orchestrator ruling, finding #1): the single line this exhaustive
  // Record needs now that KnowledgeSourceType includes "url" — this file otherwise belongs to
  // TASK-0013, not TASK-0016.4.
  url: "Website",
};

export function describeSourceType(sourceType: KnowledgeSourceType): string {
  return SOURCE_TYPE_WORD[sourceType];
}

/** Short, human-checkable form of a content_sha256 for the sources list/detail view. */
function shortSha(sha256: string): string {
  return sha256.slice(0, 8);
}

export function activeVersionIndicator(source: KnowledgeSource): string {
  if (!source.active_version) {
    return "No active version yet";
  }
  return `Active: v${source.active_version.version} (${shortSha(source.active_version.content_sha256)})`;
}

/**
 * Per-source error line for a failed training job (§2: "each failure marking the job failed
 * with a visible error"). Never assumes `error` is non-null on a failed job — the type only
 * promises `string | null`.
 */
export function sourceErrorText(source: KnowledgeSource): string | null {
  const job = source.latest_job;
  if (!job || job.status !== "failed") {
    return null;
  }
  return job.error ?? "Training failed.";
}

/**
 * True when the newest version has not (yet) become the active/serving one — the
 * edit-then-preview-unchanged-until-retrain journey (phase2-contracts.md §10) needs this to
 * show "version N staged — train to activate" rather than implying the edit already took
 * effect.
 */
export function needsTraining(source: KnowledgeSource): boolean {
  if (!source.latest_version) {
    return false;
  }
  return source.latest_version.id !== source.active_version?.id;
}

// §11.1/§11.4: `superseded` widens the terminal set — a queued job superseded by a newer train
// is terminal and pollable, never left running forever. Exported as the single source of truth
// so a card/board never carries its own component-local terminal-status constant that can drift
// from the contract.
export const JOB_TERMINAL_STATUSES: readonly IngestionJobStatus[] = ["succeeded", "failed", "superseded"];

export function isJobTerminal(status: IngestionJobStatus): boolean {
  return JOB_TERMINAL_STATUSES.includes(status);
}

/**
 * Renders a job status as a label/tone pair. Deliberately keeps the raw lowercase wording for
 * queued/running/succeeded/failed — e2e specs match job-status text against those exact strings
 * (`/Job: succeeded/`, etc.) — and only special-cases `superseded`: it is a normal outcome of a
 * newer train winning a race, not a failure, so it reads as "Superseded" with a neutral tone
 * rather than the raw enum value or a danger tone that would read as an error.
 */
const JOB_STATUS_DISPLAY: Record<IngestionJobStatus, { label: string; tone: StatusTone }> = {
  queued: { label: "queued", tone: "neutral" },
  running: { label: "running", tone: "info" },
  succeeded: { label: "succeeded", tone: "success" },
  failed: { label: "failed", tone: "danger" },
  superseded: { label: "Superseded", tone: "neutral" },
};

export function describeJobStatus(status: IngestionJobStatus): { label: string; tone: StatusTone } {
  return JOB_STATUS_DISPLAY[status];
}

/**
 * "On terminal -> refresh exactly once" as a pure, testable decision (no jsdom/@testing-library
 * in this project, so a component test isn't available): the card calls this on every job
 * update it observes (the initial train response, and each poll tick) and only the FIRST time a
 * given job id is observed terminal should it trigger a refetch of the source. `refreshedJobId`
 * is the caller's record of the last job id it already refreshed for.
 */
export function shouldRefreshOnJobUpdate(
  latestJob: Pick<IngestionJob, "id" | "status">,
  refreshedJobId: string | null,
): boolean {
  return isJobTerminal(latestJob.status) && refreshedJobId !== latestJob.id;
}

// TASK-0011 (e), §12.1: `Source.file` is populated only for source_type "file". Byte
// formatting: < 1024 bytes stays in whole bytes ("512 B"); at 1024 and above it switches to
// KB/MB/GB with one decimal place ("1.2 MB") — 1024-based (binary) units, matching the backend's
// own byte_size, not 1000-based SI units.
//
// TASK-0013: exported (was private) as `formatBytes` — the storage bar (TASK-0013.4) needs the
// exact same formatting this module already pins for describeFileSource, so it is reused
// rather than reimplemented and risking drift.
const BYTE_UNITS: readonly string[] = ["B", "KB", "MB", "GB", "TB"];

export function formatBytes(byteSize: number): string {
  if (byteSize < 1024) {
    return `${byteSize} B`;
  }
  let value = byteSize;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < BYTE_UNITS.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(1)} ${BYTE_UNITS[unitIndex]}`;
}

const SCAN_STATUS_WORD: Record<ScanStatus, string> = {
  pending: "scan pending",
  clean: "scan clean",
  flagged: "scan flagged",
  skipped: "scan skipped",
};

// blob_state is rendered verbatim (matches the backend enum word-for-word) except "finalized",
// which is the common/expected case and reads fine as-is too — kept as an explicit map (rather
// than passed through unchanged) so a future blob_state addition fails a lookup instead of
// silently rendering an unreviewed raw enum value.
const BLOB_STATE_WORD: Record<BlobState, string> = {
  reserved: "reserved",
  written: "written",
  finalized: "finalized",
  orphaned: "orphaned",
  deleted: "deleted",
};

/**
 * Pure formatter for a knowledge source's file block (§12.1's `Source.file`), e.g.
 * "report.pdf · 1.2 MB · finalized · scan pending". Returns null for a text/qa source (`file`
 * is null). No component/rendering here — the upload UI is TASK-0013; this is the single
 * source of truth for how a file source's metadata reads as text, so a future card doesn't grow
 * its own ad hoc formatting that can drift from this one.
 */
export function describeFileSource(source: KnowledgeSource): string | null {
  if (!source.file) {
    return null;
  }
  const { name, byte_size, scan_status, blob_state } = source.file;
  return `${name} · ${formatBytes(byte_size)} · ${describeBlobState(blob_state)} · ${SCAN_STATUS_WORD[scan_status]}`;
}

/**
 * Review fix (post-0013.2): FileSourceRow rendered raw `file.blob_state` directly instead of
 * going through BLOB_STATE_WORD like describeFileSource already does, the one enum in this
 * module a component read past the lookup. Exported so every blob_state render site — this
 * one included — goes through the same fail-loud lookup.
 */
export function describeBlobState(blobState: BlobState): string {
  return BLOB_STATE_WORD[blobState];
}

/**
 * Pure formatter for a file source's scan result (§13.1's `scan_engine`/`scan_signature_version`
 * additions to `Source.file`), e.g. "scan clean · clamav (signatures 1.2.3)". Exported now so
 * TASK-0013's upload UI has a single, vitest-pinned source of truth for the wording rather than
 * growing its own ad hoc formatting; it does no date formatting of `scanned_at` — that stays
 * TASK-0013's concern. Both `scan_engine` and `scan_signature_version` are null until a scan (or
 * rescan) has actually run, so both are omitted from the rendered string in that case.
 */
export function describeScan(
  file: Pick<FileSourceSummary, "scan_status" | "scan_engine" | "scan_signature_version">,
): string {
  const { scan_status, scan_engine, scan_signature_version } = file;
  const base = scan_engine ? `${SCAN_STATUS_WORD[scan_status]} · ${scan_engine}` : SCAN_STATUS_WORD[scan_status];
  return scan_signature_version ? `${base} (signatures ${scan_signature_version})` : base;
}

/**
 * §17.2's labelling rule, verbatim: "Latest (not yet live)" / "Active (what the agent uses)",
 * never one shown as the other. Single source of truth for the exact wording — VersionPreview
 * renders this string as its heading rather than composing its own.
 */
export function describeVersionRole(which: "latest" | "active"): string {
  return which === "latest" ? "Latest (not yet live)" : "Active (what the agent uses)";
}

/**
 * Renders `Source.file.scan_status` as a label/tone pair for the scan badge (FileSourceRow /
 * SourceFilters). Follows the same explicit-Record-lookup rule as STATUS_DISPLAY/
 * JOB_STATUS_DISPLAY above and BLOB_STATE_WORD's comment: a future scan_status addition fails
 * a lookup instead of silently rendering an unreviewed raw enum value. `flagged` is `danger`
 * tone deliberately — it is the one scan outcome a viewer must not miss.
 */
const SCAN_BADGE: Record<ScanStatus, { label: string; tone: StatusTone }> = {
  pending: { label: "Pending", tone: "info" },
  clean: { label: "Clean", tone: "success" },
  flagged: { label: "Flagged", tone: "danger" },
  skipped: { label: "Skipped", tone: "neutral" },
};

export function scanBadge(scanStatus: ScanStatus): { label: string; tone: StatusTone } {
  return SCAN_BADGE[scanStatus];
}
