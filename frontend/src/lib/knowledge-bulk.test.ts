import { describe, expect, it } from "vitest";
import {
  isTypedBulkDisableCountConfirmed,
  mapBulkResultsById,
  needsRetrainAfterReenable,
  summarizeBulkResults,
} from "./knowledge-bulk";
import { BulkResultRow, KnowledgeSource } from "./types";

// Pure-function tests, no DOM — see knowledge-source-filters.test.ts's header comment for why.

// Fixture builder local to this test file, matching knowledge-file-filters.test.ts's own
// (this project has no jsdom/@testing-library — every frontend unit test is a pure-function
// test against manufactured data, per EXP-0007).
function makeSource(overrides: Partial<KnowledgeSource> = {}): KnowledgeSource {
  return {
    id: "s1",
    agent_id: "agent-1",
    source_type: "url",
    title: "Example site",
    status: "staged",
    active_version: null,
    latest_version: null,
    latest_job: null,
    file: null,
    disabled_at: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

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

// Bug fix (found by .7's headed run, task/0016-5fix): the original predicate
// (`disabled_at === null && needsTraining(source)`, private to SourcesBoard.tsx and untested by
// vitest) fired on a brand-new url source, not only a genuinely re-enabled one — a freshly
// created source's first version is staged/inactive by design, so `needsTraining` is true from
// creation, before any training has ever run. Moved here as an exported, pure, tested function
// (SourcesBoard.tsx now imports it) rather than an untestable component-local one.
describe("needsRetrainAfterReenable", () => {
  it("is false for a brand-new source that has never been trained (the reported false positive)", () => {
    const source = makeSource({
      disabled_at: null,
      active_version: null,
      latest_version: { id: "v1", version: 1, content_sha256: "abc", status: "staged", created_at: "2026-01-01T00:00:00Z" },
      latest_job: null,
    });
    expect(needsRetrainAfterReenable(source)).toBe(false);
  });

  it("is true for a source that served before (latest_job succeeded) and now has no active version and is not disabled", () => {
    const source = makeSource({
      disabled_at: null,
      active_version: null,
      latest_version: { id: "v1", version: 1, content_sha256: "abc", status: "active", created_at: "2026-01-01T00:00:00Z" },
      latest_job: { id: "job-1", status: "succeeded", error: null, finished_at: "2026-01-02T00:00:00Z" },
    });
    expect(needsRetrainAfterReenable(source)).toBe(true);
  });

  it("is false while the source is currently active (has an active version) regardless of latest_job", () => {
    const source = makeSource({
      disabled_at: null,
      active_version: { id: "v1", version: 1, content_sha256: "abc", created_at: "2026-01-01T00:00:00Z" },
      latest_job: { id: "job-1", status: "succeeded", error: null, finished_at: "2026-01-02T00:00:00Z" },
    });
    expect(needsRetrainAfterReenable(source)).toBe(false);
  });

  it("is false while the source is disabled, even if it served before", () => {
    const source = makeSource({
      disabled_at: "2026-01-03T00:00:00Z",
      active_version: null,
      latest_job: { id: "job-1", status: "succeeded", error: null, finished_at: "2026-01-02T00:00:00Z" },
    });
    expect(needsRetrainAfterReenable(source)).toBe(false);
  });

  it("is false when the only job on record failed (never actually served) — a never-trained source, not a re-enabled one", () => {
    const source = makeSource({
      disabled_at: null,
      active_version: null,
      latest_version: { id: "v1", version: 1, content_sha256: "abc", status: "failed", created_at: "2026-01-01T00:00:00Z" },
      latest_job: { id: "job-1", status: "failed", error: "boom", finished_at: "2026-01-01T00:05:00Z" },
    });
    expect(needsRetrainAfterReenable(source)).toBe(false);
  });

  it("is false while a retrain is queued or running, even for a source that served before", () => {
    for (const status of ["queued", "running"] as const) {
      const source = makeSource({
        disabled_at: null,
        active_version: null,
        latest_job: { id: "job-2", status, error: null, finished_at: null },
      });
      expect(needsRetrainAfterReenable(source)).toBe(false);
    }
  });

  it("is true when latest_version.status is 'active' or 'superseded' even with no job history at all", () => {
    // A version that was genuinely activated (by activate_version) keeps that status verbatim
    // after a later disable+enable clears the pointer — enable_source never touches
    // knowledge_source_versions. This is the signal a directly-seeded fixture (one that points
    // active_version_id at a version without going through the real activation write) would
    // need to set for this predicate to recognise it, and is checked independently of
    // latest_job so a source activated by a path that predates job tracking is still caught.
    for (const status of ["active", "superseded"] as const) {
      const source = makeSource({
        disabled_at: null,
        active_version: null,
        latest_version: { id: "v1", version: 1, content_sha256: "abc", status, created_at: "2026-01-01T00:00:00Z" },
        latest_job: null,
      });
      expect(needsRetrainAfterReenable(source)).toBe(true);
    }
  });

  it("is false when neither signal indicates a prior activation (the seed-fixture gap this predicate cannot see through)", () => {
    const source = makeSource({
      disabled_at: null,
      active_version: null,
      latest_version: { id: "v1", version: 1, content_sha256: "abc", status: "staged", created_at: "2026-01-01T00:00:00Z" },
      latest_job: null,
    });
    expect(needsRetrainAfterReenable(source)).toBe(false);
  });
});
