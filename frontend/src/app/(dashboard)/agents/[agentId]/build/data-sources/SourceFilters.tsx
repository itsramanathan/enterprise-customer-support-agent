"use client";

import { useState } from "react";
import {
  SCAN_STATUS_FILTER_OPTIONS,
  SOURCE_TYPE_FILTER_OPTIONS,
  ScanStatusFilterValue,
  SourceTypeFilterValue,
} from "@/lib/knowledge-file-filters";
import { isSourceQueryTooLong, SOURCE_QUERY_MAX_LENGTH } from "@/lib/knowledge-source-filters";
import { SourceListFilters } from "@/lib/types";

interface SourceFiltersProps {
  // Server-side filters (§16.3) — the URL is the source of truth, passed straight through from
  // page.tsx's parsed searchParams; this component never holds them in local state (Known trap:
  // "the client component must not hold the filter in useState as the source of truth").
  filters: SourceListFilters;
  onFiltersChange: (next: SourceListFilters) => void;
  // The file-scan sub-filter has no server-side equivalent (TASK-0013, unchanged) and stays
  // client-only view state, layered on top of the server-filtered page via `filterSources`.
  scanStatus: ScanStatusFilterValue;
  onScanStatusChange: (value: ScanStatusFilterValue) => void;
}

const STATUS_FILTER_OPTIONS: ReadonlyArray<{ value: "" | NonNullable<SourceListFilters["status"]>; label: string }> = [
  { value: "", label: "All availability" },
  { value: "active", label: "Active (serving)" },
  { value: "disabled", label: "Disabled" },
  { value: "never_trained", label: "Never trained / not serving" },
];

/**
 * Search and filter bar above the sources list (docs/specs/phase2-contracts.md §16.3, TASK-0016
 * brief §2). `q` and the new "Availability" filter are server-side (page.tsx re-fetches through
 * `apiClient.listSources`'s filters — the server does the filtering, never this component). The
 * "Type" select is the SAME control TASK-0013 shipped (`source-filter-type`, unchanged test id
 * and options — `e2e/tests/knowledge-file-journey-steps.ts` selects "file" on it and then
 * expects the scan sub-filter to appear, both preserved verbatim); it now ALSO drives the
 * server's `?source_type=` param, since its five option values (all/text/qa/file/url) already
 * match that closed vocabulary exactly — no second "type" control is introduced. The Scan
 * sub-filter (`source-filter-scan`) stays exactly as it was: client-only, visible only when the
 * type filter is "file".
 */
export function SourceFilters({ filters, onFiltersChange, scanStatus, onScanStatusChange }: SourceFiltersProps) {
  const [draftQ, setDraftQ] = useState(filters.q ?? "");
  // "Adjusting state when a prop changes" (React's own recommended pattern, not an effect):
  // keeps the search box in sync with the URL when it changes from elsewhere (back/forward
  // navigation, a filter cleared by the empty-state link) — the URL stays the single source of
  // truth; this local state is only an in-progress edit buffer before submit.
  const [prevFiltersQ, setPrevFiltersQ] = useState(filters.q);
  if (filters.q !== prevFiltersQ) {
    setPrevFiltersQ(filters.q);
    setDraftQ(filters.q ?? "");
  }

  const typeValue: SourceTypeFilterValue = filters.source_type ?? "all";
  const statusValue = filters.status ?? "";

  function submitQ() {
    const trimmed = draftQ.trim();
    if (isSourceQueryTooLong(trimmed)) {
      return;
    }
    onFiltersChange({ ...filters, q: trimmed.length > 0 ? trimmed : undefined });
  }

  function handleTypeChange(value: SourceTypeFilterValue) {
    onFiltersChange({ ...filters, source_type: value === "all" ? undefined : value });
    if (value !== "file") {
      onScanStatusChange("all");
    }
  }

  function handleStatusChange(value: "" | NonNullable<SourceListFilters["status"]>) {
    onFiltersChange({ ...filters, status: value === "" ? undefined : value });
  }

  return (
    <div className="source-filters" data-testid="source-filters">
      <form
        className="source-filters__field source-filters__search"
        onSubmit={(event) => {
          event.preventDefault();
          submitQ();
        }}
      >
        Search
        <input
          type="search"
          value={draftQ}
          maxLength={SOURCE_QUERY_MAX_LENGTH}
          placeholder="Title or seed URL"
          data-testid="source-filter-q"
          onChange={(event) => setDraftQ(event.target.value)}
        />
        <button type="submit" data-testid="source-filter-q-submit">
          Search
        </button>
      </form>

      <label className="source-filters__field">
        Type
        <select
          value={typeValue}
          data-testid="source-filter-type"
          onChange={(event) => handleTypeChange(event.target.value as SourceTypeFilterValue)}
        >
          {SOURCE_TYPE_FILTER_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>

      <label className="source-filters__field">
        Availability
        <select
          value={statusValue}
          data-testid="source-filter-status"
          onChange={(event) =>
            handleStatusChange(event.target.value as "" | NonNullable<SourceListFilters["status"]>)
          }
        >
          {STATUS_FILTER_OPTIONS.map((option) => (
            <option key={option.value || "all"} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>

      {typeValue === "file" ? (
        <label className="source-filters__field">
          Scan
          <select
            value={scanStatus}
            data-testid="source-filter-scan"
            onChange={(event) => onScanStatusChange(event.target.value as ScanStatusFilterValue)}
          >
            {SCAN_STATUS_FILTER_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
      ) : null}
    </div>
  );
}
