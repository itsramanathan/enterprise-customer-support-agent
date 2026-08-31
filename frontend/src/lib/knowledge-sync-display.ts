import { SyncState } from "./types";

/**
 * Pure presentation logic for a url source's sync state (§16.2/§4c's `SyncState`).
 * `lib/knowledge-source-display.ts` and `lib/storage-display.ts` are this module's precedents:
 * no network, no React — these only shape already-fetched data into label strings, so every
 * boundary (never synced, no schedule, a stale-but-present next_sync_at) is testable without a
 * backend (EXP-0007).
 */

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

/**
 * Coarse relative-time label ("3 hours ago", "in 2 days"), rounded down to the largest whole
 * unit — a display convenience, never a precise duration. `null`/unparseable input renders the
 * given `fallback` ("never" for a sync timestamp, "unknown" by default) rather than "Invalid
 * Date" or a fabricated time.
 */
export function describeRelativeTime(iso: string | null, now: Date, fallback = "unknown"): string {
  if (iso === null) {
    return fallback;
  }
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) {
    return fallback;
  }
  const deltaMs = then.getTime() - now.getTime();
  const past = deltaMs <= 0;
  const absMs = Math.abs(deltaMs);

  let value: number;
  let unit: string;
  if (absMs < HOUR_MS) {
    value = Math.max(1, Math.floor(absMs / MINUTE_MS));
    unit = value === 1 ? "minute" : "minutes";
  } else if (absMs < DAY_MS) {
    value = Math.floor(absMs / HOUR_MS);
    unit = value === 1 ? "hour" : "hours";
  } else {
    value = Math.floor(absMs / DAY_MS);
    unit = value === 1 ? "day" : "days";
  }

  return past ? `${value} ${unit} ago` : `in ${value} ${unit}`;
}

export interface SyncStateDescription {
  lastSyncedLabel: string;
  nextSyncLabel: string;
  lastSyncErrorText: string | null;
  pageCountLabel: string;
  tombstonedLabel: string;
}

/**
 * Turns a `SyncState` (plus the owning source's `crawl_config.schedule_enabled`, which is the
 * AUTHORITY on whether a schedule is active — `next_sync_at` alone can be stale, e.g. left over
 * from before scheduling was turned off) into display strings.
 *
 * `last_sync_error` is rendered VERBATIM (`lastSyncErrorText`) — it is a translated code from
 * `adapters/knowledge/errors.py::USER_MESSAGES`
 * (`tests/api/test_url_crawl.py::test_last_sync_error_is_a_translated_code_not_an_exception_string`
 * is what guarantees this is safe to show as-is). This module holds NO lookup table mapping
 * codes to friendlier text — that table would drift from the backend's, and contracts §17.4
 * already puts error copy authorship in the backend.
 */
export function describeSyncState(
  state: SyncState,
  now: Date,
  schedule: { schedule_enabled: boolean } = { schedule_enabled: true },
): SyncStateDescription {
  return {
    lastSyncedLabel:
      state.last_synced_at === null
        ? "never synced"
        : `synced ${describeRelativeTime(state.last_synced_at, now)}`,
    nextSyncLabel: schedule.schedule_enabled
      ? `next sync ${describeRelativeTime(state.next_sync_at, now, "not scheduled")}`
      : "not scheduled",
    lastSyncErrorText: state.last_sync_error,
    pageCountLabel: `${state.page_count} pages`,
    tombstonedLabel: `${state.tombstoned_count} pages no longer on the site`,
  };
}
