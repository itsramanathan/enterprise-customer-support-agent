import { describe, expect, it } from "vitest";
import { describeSyncState, describeRelativeTime } from "./knowledge-sync-display";
import { SyncState } from "./types";

const NOW = new Date("2026-08-30T12:00:00.000Z");

function state(overrides: Partial<SyncState> = {}): SyncState {
  return {
    last_synced_at: null,
    next_sync_at: null,
    last_sync_error: null,
    page_count: 0,
    tombstoned_count: 0,
    ...overrides,
  };
}

describe("describeRelativeTime", () => {
  it("renders a past timestamp relative to now", () => {
    expect(describeRelativeTime("2026-08-30T11:00:00.000Z", NOW)).toBe("1 hour ago");
  });

  it("renders a future timestamp relative to now", () => {
    expect(describeRelativeTime("2026-08-30T13:00:00.000Z", NOW)).toBe("in 1 hour");
  });

  it("renders null as the given fallback", () => {
    expect(describeRelativeTime(null, NOW, "never")).toBe("never");
  });
});

describe("describeSyncState", () => {
  it('shows "never synced" for a null last_synced_at, never a fabricated date', () => {
    const d = describeSyncState(state({ last_synced_at: null }), NOW);
    expect(d.lastSyncedLabel).toBe("never synced");
  });

  it("shows the relative last-synced time when present", () => {
    const d = describeSyncState(state({ last_synced_at: "2026-08-30T11:00:00.000Z" }), NOW);
    expect(d.lastSyncedLabel).toContain("1 hour ago");
  });

  it('shows "not scheduled" for next_sync_at when the source is not on a schedule, even if next_sync_at is non-null', () => {
    // A source can carry a stale next_sync_at from before schedule_enabled was turned off;
    // the UI reads schedule_enabled as the authority, never next_sync_at's mere presence.
    const d = describeSyncState(
      state({ next_sync_at: "2026-09-01T00:00:00.000Z" }),
      NOW,
      { schedule_enabled: false },
    );
    expect(d.nextSyncLabel).toBe("not scheduled");
  });

  it("shows the relative next-sync time when scheduled", () => {
    const d = describeSyncState(
      state({ next_sync_at: "2026-08-30T13:00:00.000Z" }),
      NOW,
      { schedule_enabled: true },
    );
    expect(d.nextSyncLabel).toContain("in 1 hour");
  });

  it("renders last_sync_error verbatim, unmodified — no TypeScript error-code lookup table", () => {
    const d = describeSyncState(state({ last_sync_error: "We could not reach this site right now." }), NOW);
    expect(d.lastSyncErrorText).toBe("We could not reach this site right now.");
  });

  it("has no error text when last_sync_error is null", () => {
    const d = describeSyncState(state({ last_sync_error: null }), NOW);
    expect(d.lastSyncErrorText).toBeNull();
  });

  it("passes page_count and tombstoned_count through, formatted", () => {
    const d = describeSyncState(state({ page_count: 42, tombstoned_count: 3 }), NOW);
    expect(d.pageCountLabel).toContain("42");
    expect(d.tombstonedLabel).toContain("3");
  });
});
