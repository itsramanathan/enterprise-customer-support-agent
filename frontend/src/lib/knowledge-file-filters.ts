import { KnowledgeSource, KnowledgeSourceStatus, KnowledgeSourceType, ScanStatus } from "./types";

/**
 * View-state filters for the Build > Data sources list (TASK-0013 §5, docs/
 * phase2-remaining-plan.md:232-239's "type/status filters"). Pure module — no jsdom /
 * @testing-library in this project (knowledge-source-display.ts:99-104), so this is
 * vitest-testable in isolation and SourcesBoard holds no second copy of the sources list
 * (SourcesBoard.tsx:19-25) — filters are applied to the server-fetched list on every render,
 * never a client-side cache of it.
 */

export type SourceTypeFilterValue = "all" | KnowledgeSourceType;
export type SourceStatusFilterValue = "all" | KnowledgeSourceStatus;
export type ScanStatusFilterValue = "all" | ScanStatus;

export interface SourceFilterValue {
  type: SourceTypeFilterValue;
  status: SourceStatusFilterValue;
  // Only meaningful (and only shown in the UI) when type === "file"; omitted or "all" means
  // "do not filter by scan status".
  scanStatus?: ScanStatusFilterValue;
}

// Explicit Record<KnowledgeSourceType, string> — not a hand-written options array — so a future
// source_type addition (e.g. "url") fails typecheck right here (a missing key on a Record
// literal is a compile error) instead of silently omitting a filter option, the same rule
// knowledge-source-display.ts's STATUS_DISPLAY/SCAN_BADGE/SOURCE_TYPE_WORD already follow.
const SOURCE_TYPE_FILTER_LABEL: Record<KnowledgeSourceType, string> = {
  text: "Text",
  qa: "Q&A",
  file: "File",
  // TASK-0016.4 carve-out (orchestrator ruling, finding #1): the single line this exhaustive
  // Record needs now that KnowledgeSourceType includes "url" — this file otherwise belongs to
  // TASK-0013, not TASK-0016.4.
  url: "Website",
};

export const SOURCE_TYPE_FILTER_OPTIONS: ReadonlyArray<{ value: SourceTypeFilterValue; label: string }> = [
  { value: "all", label: "All types" },
  ...(Object.keys(SOURCE_TYPE_FILTER_LABEL) as KnowledgeSourceType[]).map((value) => ({
    value,
    label: SOURCE_TYPE_FILTER_LABEL[value],
  })),
];

export const SOURCE_STATUS_FILTER_OPTIONS: ReadonlyArray<{ value: SourceStatusFilterValue; label: string }> = [
  { value: "all", label: "All statuses" },
  { value: "empty", label: "Empty" },
  { value: "staged", label: "Staged" },
  { value: "active", label: "Active" },
  { value: "failed", label: "Failed" },
  { value: "disabled", label: "Disabled" },
];

export const SCAN_STATUS_FILTER_OPTIONS: ReadonlyArray<{ value: ScanStatusFilterValue; label: string }> = [
  { value: "all", label: "All scans" },
  { value: "pending", label: "Pending" },
  { value: "clean", label: "Clean" },
  { value: "flagged", label: "Flagged" },
  { value: "skipped", label: "Skipped" },
];

/**
 * Conjunctive filter over `sources`. `type`/`status` express "is this source of this
 * type/status" in the specification's own language (§6's derived `Source.status`, §12.1's
 * `source_type`), not a copy of a component's control flow (EXP-0008). `scanStatus`, when set
 * to anything but "all", additionally requires `source.file !== null` — a non-file source is
 * excluded outright rather than compared against an absent scan status. `byte_size: 0` and
 * other falsy-but-legitimate field values are never treated as "absent" anywhere here.
 */
/**
 * Review fix (post-0013.2): SourceFilters.tsx previously spread `{...value, type}` directly on
 * a type change, which left a stale `scanStatus` set (e.g. "flagged") once the scan filter
 * itself was no longer shown — the value was invisible but still active, so `filterSources`
 * would keep applying it to types it no longer makes sense for. This is the single place a
 * `type` change is applied, so a call site can never forget to reset it. Resets `scanStatus` to
 * "all" whenever the new type is not "file" (the scan filter is meaningless for text/qa
 * sources — `Source.file` is null for both); leaves it untouched when switching to or staying
 * on "file".
 */
export function setSourceTypeFilter(
  filters: SourceFilterValue,
  type: SourceTypeFilterValue,
): SourceFilterValue {
  if (type === "file") {
    return { ...filters, type };
  }
  return { ...filters, type, scanStatus: "all" };
}

export function filterSources(sources: KnowledgeSource[], filters: SourceFilterValue): KnowledgeSource[] {
  return sources.filter((source) => {
    if (filters.type !== "all" && source.source_type !== filters.type) {
      return false;
    }
    if (filters.status !== "all" && source.status !== filters.status) {
      return false;
    }
    if (filters.scanStatus && filters.scanStatus !== "all") {
      if (source.file === null || source.file.scan_status !== filters.scanStatus) {
        return false;
      }
    }
    return true;
  });
}
