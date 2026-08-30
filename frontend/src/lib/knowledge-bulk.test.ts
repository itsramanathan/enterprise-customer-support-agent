import { describe, expect, it } from "vitest";
import {
  isTypedBulkDisableCountConfirmed,
  mapBulkResultsById,
  summarizeBulkResults,
} from "./knowledge-bulk";
import { BulkResultRow } from "./types";

// Pure-function tests, no DOM — see knowledge-source-filters.test.ts's header comment for why.

describe("summarizeBulkResults", () => {
  it("counts each status and reports partial success as the normal case", () => {
    const results: BulkResultRow[] = [
      { id: "a", status: "queued", job_id: "job-1" },
      { id: "b", status: "queued", job_id: "job-2" },
      { id: "c", status: "skipped", reason: "already syncing" },
      { id: "d", status: "not_found" },
    ];
    const summary = summarizeBulkResults(results);
    expect(summary.counts).toEqual({ queued: 2, disabled: 0, enabled: 0, skipped: 1, not_found: 1 });
    expect(summary.rows).toHaveLength(4);
  });

  it("renders the backend's skipped reason verbatim, per-row", () => {
    const results: BulkResultRow[] = [
      { id: "a", status: "skipped", reason: "a train job is already queued for this source" },
    ];
    const summary = summarizeBulkResults(results);
    expect(summary.rows[0].message).toBe("a train job is already queued for this source");
  });

  it("not_found renders neutral copy that never distinguishes cause", () => {
    const results: BulkResultRow[] = [
      { id: "a", status: "not_found" },
      { id: "b", status: "not_found" },
    ];
    const summary = summarizeBulkResults(results);
    // Both rows read identically — the backend deliberately makes "deleted" and "belongs to
    // another agent" indistinguishable (test_an_out_of_agent_id_is_not_found_and_does_not_fail_the_call),
    // and the UI must not undo that.
    expect(summary.rows[0].message).toBe(summary.rows[1].message);
    expect(summary.rows[0].message.toLowerCase()).not.toContain("agent");
    expect(summary.rows[0].message.toLowerCase()).not.toContain("belongs");
  });

  it("an enabled row's message says training is required, not that it is now serving", () => {
    const summary = summarizeBulkResults([{ id: "a", status: "enabled" }]);
    expect(summary.rows[0].message.toLowerCase()).toContain("train");
  });

  it("on an empty result list returns zeroed counts and no rows", () => {
    const summary = summarizeBulkResults([]);
    expect(summary.counts).toEqual({ queued: 0, disabled: 0, enabled: 0, skipped: 0, not_found: 0 });
    expect(summary.rows).toEqual([]);
  });
});

describe("mapBulkResultsById", () => {
  it("matches results to a request that deduped and came back shorter than what was sent", () => {
    // Backend contract: ids are deduplicated preserving first occurrence, so a request of
    // [a, b, a] returns exactly two rows (a, b) — the caller must resolve the THIRD entry (the
    // repeated "a") to the SAME row as the first, never leave it unresolved or misattributed.
    const requestedIds = ["a", "b", "a"];
    const results: BulkResultRow[] = [
      { id: "a", status: "queued", job_id: "job-1" },
      { id: "b", status: "skipped", reason: "busy" },
    ];
    const byId = mapBulkResultsById(results);
    const resolved = requestedIds.map((id) => byId.get(id));
    expect(resolved[0]).toEqual({ id: "a", status: "queued", job_id: "job-1" });
    expect(resolved[1]).toEqual({ id: "b", status: "skipped", reason: "busy" });
    expect(resolved[2]).toEqual(resolved[0]);
    expect(resolved[2]).not.toEqual(resolved[1]);
  });

  it("an id with no matching result is undefined, never silently defaulted to another row", () => {
    const byId = mapBulkResultsById([{ id: "a", status: "queued" }]);
    expect(byId.get("nonexistent")).toBeUndefined();
  });
});

describe("isTypedBulkDisableCountConfirmed", () => {
  it("accepts the exact count as a plain digit string", () => {
    expect(isTypedBulkDisableCountConfirmed("7", 7)).toBe(true);
  });

  it("rejects a wrong number", () => {
    expect(isTypedBulkDisableCountConfirmed("6", 7)).toBe(false);
    expect(isTypedBulkDisableCountConfirmed("70", 7)).toBe(false);
  });

  it("rejects an empty or whitespace-only input", () => {
    expect(isTypedBulkDisableCountConfirmed("", 7)).toBe(false);
    expect(isTypedBulkDisableCountConfirmed("   ", 7)).toBe(false);
  });

  it("rejects non-numeric input, including one that merely starts with the right digits", () => {
    expect(isTypedBulkDisableCountConfirmed("7 sources", 7)).toBe(false);
    expect(isTypedBulkDisableCountConfirmed("seven", 7)).toBe(false);
  });

  it("tolerates surrounding whitespace around a correct digit string", () => {
    expect(isTypedBulkDisableCountConfirmed("  7  ", 7)).toBe(true);
  });

  it("rejects a leading-zero-padded form that is not the plain count", () => {
    expect(isTypedBulkDisableCountConfirmed("07", 7)).toBe(false);
  });
});
