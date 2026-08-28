import { KnowledgeSource, KnowledgeSourceStatus } from "./types";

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
