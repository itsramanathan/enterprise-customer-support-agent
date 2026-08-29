import { formatBytes, scanBadge } from "@/lib/knowledge-source-display";
import { FileSourceSummary } from "@/lib/types";

interface FileSourceRowProps {
  file: FileSourceSummary;
}

/**
 * Metadata-only row for a file source (§17 plan mapping: "file rows (name, size, type, scan
 * badge)"). Renders only what `Source.file` (§12.1/§13.1) already carries — never fetches or
 * renders the raw bytes (INV-KNOW-0005; the download relay is §17.3's own component).
 */
export function FileSourceRow({ file }: FileSourceRowProps) {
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
        {file.blob_state}
      </span>
    </div>
  );
}
