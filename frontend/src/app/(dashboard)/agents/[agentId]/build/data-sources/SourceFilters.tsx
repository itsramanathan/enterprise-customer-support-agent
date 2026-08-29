"use client";

import {
  SCAN_STATUS_FILTER_OPTIONS,
  SOURCE_STATUS_FILTER_OPTIONS,
  SOURCE_TYPE_FILTER_OPTIONS,
  ScanStatusFilterValue,
  SourceFilterValue,
  SourceStatusFilterValue,
  SourceTypeFilterValue,
  setSourceTypeFilter,
} from "@/lib/knowledge-file-filters";

interface SourceFiltersProps {
  value: SourceFilterValue;
  onChange: (value: SourceFilterValue) => void;
}

/**
 * Type/status filters above the sources list (§5 plan mapping). View state only — SourcesBoard
 * still holds no local copy of the sources list (SourcesBoard.tsx:19-25); this component just
 * reports the caller's selection back up. The scan-status filter only appears when `type` is
 * "file", since scan_status is meaningless for text/qa sources (Source.file is null for both).
 */
export function SourceFilters({ value, onChange }: SourceFiltersProps) {
  return (
    <div className="source-filters" data-testid="source-filters">
      <label className="source-filters__field">
        Type
        <select
          value={value.type}
          data-testid="source-filter-type"
          onChange={(event) =>
            onChange(setSourceTypeFilter(value, event.target.value as SourceTypeFilterValue))
          }
        >
          {SOURCE_TYPE_FILTER_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>

      <label className="source-filters__field">
        Status
        <select
          value={value.status}
          data-testid="source-filter-status"
          onChange={(event) =>
            onChange({ ...value, status: event.target.value as SourceStatusFilterValue })
          }
        >
          {SOURCE_STATUS_FILTER_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>

      {value.type === "file" ? (
        <label className="source-filters__field">
          Scan
          <select
            value={value.scanStatus ?? "all"}
            data-testid="source-filter-scan"
            onChange={(event) =>
              onChange({ ...value, scanStatus: event.target.value as ScanStatusFilterValue })
            }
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
