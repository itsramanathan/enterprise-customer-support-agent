// Pure display helpers for the storage bar (agent scope, §12.7) and Settings › Storage card
// (workspace scope, §12.7/§12.8). No function here reads the network — these only shape
// numbers already fetched by a server component into label strings and a clamped fraction, so
// a boundary (zero bytes, over quota, quota_bytes = 0) is testable without a backend (EXP-0007).

import { WorkspaceStorageSummary } from "./types";
import { formatBytes } from "./knowledge-source-display";

// `used_bytes / quota_bytes`, clamped to [0, 1]. `quota_bytes <= 0` returns 0 rather than NaN
// or Infinity — a workspace with no quota configured must render as an empty bar, not a crash.
export function usedFraction(usedBytes: number, quotaBytes: number): number {
  if (quotaBytes <= 0) {
    return 0;
  }
  const fraction = usedBytes / quotaBytes;
  if (fraction < 0) {
    return 0;
  }
  if (fraction > 1) {
    return 1;
  }
  return fraction;
}

// Renders a fraction as a whole-number percent, rounding a nonzero-but-tiny fraction up to
// "1%" rather than "0%" — a workspace that has stored something should never look empty.
export function formatPercent(fraction: number): string {
  const clamped = fraction < 0 ? 0 : fraction > 1 ? 1 : fraction;
  if (clamped > 0 && clamped < 0.01) {
    return "1%";
  }
  return `${Math.round(clamped * 100)}%`;
}

export interface StorageDescription {
  usedLabel: string;
  quotaLabel: string;
  finalizedLabel: string;
  percentLabel: string;
  fraction: number;
}

// §12.7 is explicit that `used_bytes` "includes live reservations and is labelled
// separately" from `finalized_bytes` ("stored files" in the UI) — rendering one under the
// other's label makes an in-flight upload look like stored data. Keep them as separate strings.
export function describeStorage(
  summary: Pick<WorkspaceStorageSummary, "used_bytes" | "quota_bytes" | "finalized_bytes">,
): StorageDescription {
  const fraction = usedFraction(summary.used_bytes, summary.quota_bytes);
  return {
    usedLabel: `Used (including in-flight uploads): ${formatBytes(summary.used_bytes)} of ${formatBytes(summary.quota_bytes)}`,
    quotaLabel: formatBytes(summary.quota_bytes),
    finalizedLabel: `Stored files: ${formatBytes(summary.finalized_bytes)}`,
    percentLabel: formatPercent(fraction),
    fraction,
  };
}
