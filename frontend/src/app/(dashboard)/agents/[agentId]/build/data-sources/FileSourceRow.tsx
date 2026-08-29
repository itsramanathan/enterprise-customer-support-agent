import { ReactNode } from "react";
import { describeBlobState, formatBytes, scanBadge } from "@/lib/knowledge-source-display";
import { ActiveVersionSummary, FileSourceSummary, LatestVersionSummary } from "@/lib/types";

// Context handed to `fileActionsSlot` once per file version row this component renders (the
// latest row, the active row, or both). `version` is whichever of ActiveVersionSummary /
// LatestVersionSummary is available for that row — both carry `id`/`version`/`content_sha256`/
// `created_at`; only LatestVersionSummary additionally carries `status`.
export interface FileActionsSlotContext {
  sourceId: string;
  versionId: string;
  version: ActiveVersionSummary | LatestVersionSummary;
  file: FileSourceSummary;
}

interface FileSourceRowProps {
  sourceId: string;
  file: FileSourceSummary;
  latestVersion: LatestVersionSummary | null;
  activeVersion: ActiveVersionSummary | null;
  // TASK-0013.3 mount point: created empty by .2 (mirrors the uploadSlot/storageSlot pattern —
  // SourcesBoard.tsx:19-24), filled in by .3 to inject a per-version download link
  // (`<a data-testid="version-download-link">`). Default (undefined) renders nothing.
  fileActionsSlot?: (ctx: FileActionsSlotContext) => ReactNode;
}

/**
 * Metadata-only row for a file source (§17 plan mapping: "file rows (name, size, type, scan
 * badge)"). Renders only what `Source.file` (§12.1/§13.1) already carries — never fetches or
 * renders the raw bytes (INV-KNOW-0005; the download relay is §17.3's own component).
 */
export function FileSourceRow({ sourceId, file, latestVersion, activeVersion, fileActionsSlot }: FileSourceRowProps) {
  const badge = scanBadge(file.scan_status);

  return (
    <div className="file-row" data-testid="file-row">
      <span className="file-row__name" data-testid="file-row-name">
        {file.name}
      </span>
      <span className="file-row__meta" data-testid="file-row-meta">
        {file.mime_type} · {formatBytes(file.byte_size)}
      </span>
      <span
        className={`scan-badge scan-badge--${file.scan_status}`}
        data-testid="file-row-scan-badge"
      >
        {badge.label}
      </span>
      <span className="file-row__blob-state" data-testid="file-row-blob-state">
        {describeBlobState(file.blob_state)}
      </span>
      {latestVersion ? (
        <span className="file-row__actions" data-testid="file-row-actions-latest">
          {fileActionsSlot?.({ sourceId, versionId: latestVersion.id, version: latestVersion, file })}
        </span>
      ) : null}
      {activeVersion ? (
        <span className="file-row__actions" data-testid="file-row-actions-active">
          {fileActionsSlot?.({ sourceId, versionId: activeVersion.id, version: activeVersion, file })}
        </span>
      ) : null}
    </div>
  );
}
