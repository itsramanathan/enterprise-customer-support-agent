// Pure display helpers for the storage bar (agent scope, §12.7) and Settings › Storage card
// (workspace scope, §12.7/§12.8). No function here reads the network — these only shape
// numbers already fetched by a server component into label strings and a clamped fraction, so
// a boundary (zero bytes, over quota, quota_bytes = 0, and a non-finite or negative figure)
// is testable without a backend (EXP-0007).

import { WorkspaceStorageSummary } from "./types";
import { formatBytes } from "./knowledge-source-display";

// A byte count is only meaningful if it is finite and non-negative — `NaN`, `Infinity`, and a
// negative figure are all reachable inputs (a malformed response, a reconciliation glitch) and
// must never reach `formatBytes` (owned by .2, not modified here), which would render them
// verbatim as "NaN B" or "-500 B".
function isFiniteNonNegative(n: number): boolean {
  return Number.isFinite(n) && n >= 0;
}

function safeFormatBytes(n: number): string {
  return isFiniteNonNegative(n) ? formatBytes(n) : "unavailable";
}

// `used_bytes / quota_bytes`, clamped to [0, 1]. Any non-finite or negative input, or a
// `quota_bytes <= 0`, returns 0 rather than NaN or Infinity — a workspace with no usable quota
// figure must render as an empty bar, not a crash.
export function usedFraction(usedBytes: number, quotaBytes: number): number {
  if (!isFiniteNonNegative(usedBytes) || !isFiniteNonNegative(quotaBytes) || quotaBytes <= 0) {
    return 0;
  }
  const fraction = usedBytes / quotaBytes;
  return fraction > 1 ? 1 : fraction;
}

// Renders a fraction as a whole-number percent, rounding a nonzero-but-tiny fraction up to
// "<1%" rather than "0%" — a workspace that has stored something should never look empty. A
// non-finite or negative fraction (an invalid/unavailable quota) renders "unavailable", never
// "NaN%" or a negative percent.
export function formatPercent(fraction: number): string {
  if (!Number.isFinite(fraction) || fraction < 0) {
    return "unavailable";
  }
  const clamped = fraction > 1 ? 1 : fraction;
  if (clamped > 0 && clamped < 0.01) {
    return "<1%";
  }
  return `${Math.round(clamped * 100)}%`;
}

export interface StorageDescription {
  usedLabel: string;
  finalizedLabel: string;
  percentLabel: string;
  fraction: number;
}

// §12.7 is explicit that `used_bytes` "includes live reservations and is labelled
// separately" from `finalized_bytes` ("stored files" in the UI) — rendering one under the
// other's label makes an in-flight upload look like stored data. Keep them as separate strings.
// A missing/zero/invalid `quota_bytes` (or any non-finite/negative figure) degrades every
// affected label to "unavailable" rather than propagating a bad number into the UI.
export function describeStorage(
  summary: Pick<WorkspaceStorageSummary, "used_bytes" | "quota_bytes" | "finalized_bytes">,
): StorageDescription {
  const fraction = usedFraction(summary.used_bytes, summary.quota_bytes);
  const quotaValid = isFiniteNonNegative(summary.quota_bytes) && summary.quota_bytes > 0;
  const quotaStr = quotaValid ? formatBytes(summary.quota_bytes) : "unavailable";
  return {
    usedLabel: `Used (including in-flight uploads): ${safeFormatBytes(summary.used_bytes)} of ${quotaStr}`,
    finalizedLabel: `Stored files: ${safeFormatBytes(summary.finalized_bytes)}`,
    percentLabel: quotaValid ? formatPercent(fraction) : "unavailable",
    fraction,
  };
}
