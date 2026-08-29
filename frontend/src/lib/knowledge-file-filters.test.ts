import { describe, expect, it } from "vitest";
import { filterSources, setSourceTypeFilter } from "./knowledge-file-filters";
import { FileSourceSummary, KnowledgeSource } from "./types";

// Pure-function fixture builder, local to this test file (this project has no jsdom /
// @testing-library — see knowledge-source-display.ts:99-104 — so every frontend unit test is
// a pure-function test against manufactured data, never the seeded workspace, per EXP-0007).
function makeSource(overrides: Partial<KnowledgeSource> = {}): KnowledgeSource {
  return {
    id: "s1",
    agent_id: "agent-1",
    source_type: "text",
    title: "Refund policy",
    status: "empty",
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

function makeFile(overrides: Partial<FileSourceSummary> = {}): FileSourceSummary {
  return {
    name: "report.pdf",
    mime_type: "application/pdf",
    byte_size: 1024,
    scan_status: "pending",
    blob_state: "finalized",
    scan_engine: null,
    scan_signature_version: null,
    scanned_at: null,
    ...overrides,
  };
}

describe("filterSources", () => {
  it("returns every source when both filters are 'all'", () => {
    const sources = [
      makeSource({ id: "s1", source_type: "text", status: "active" }),
      makeSource({ id: "s2", source_type: "qa", status: "failed" }),
      makeSource({ id: "s3", source_type: "file", status: "staged", file: makeFile() }),
    ];
    expect(filterSources(sources, { type: "all", status: "all" })).toEqual(sources);
  });

  it("by type 'file' excludes text and qa sources", () => {
    const sources = [
      makeSource({ id: "s1", source_type: "text" }),
      makeSource({ id: "s2", source_type: "qa" }),
      makeSource({ id: "s3", source_type: "file", file: makeFile() }),
    ];
    const result = filterSources(sources, { type: "file", status: "all" });
    expect(result.map((s) => s.id)).toEqual(["s3"]);
  });

  it("by status 'failed' keeps only failed sources", () => {
    const sources = [
      makeSource({ id: "s1", status: "failed" }),
      makeSource({ id: "s2", status: "active" }),
      makeSource({ id: "s3", status: "empty" }),
    ];
    const result = filterSources(sources, { type: "all", status: "failed" });
    expect(result.map((s) => s.id)).toEqual(["s1"]);
  });

  it("by scan status keeps only file sources with that scan_status", () => {
    const sources = [
      makeSource({ id: "s1", source_type: "file", file: makeFile({ scan_status: "clean" }) }),
      makeSource({ id: "s2", source_type: "file", file: makeFile({ scan_status: "flagged" }) }),
      // Not a file source at all — must be excluded even though its own status matches nothing
      // relevant, proving the predicate checks `source.file !== null`, not a copy of a
      // component's control flow (EXP-0008).
      makeSource({ id: "s3", source_type: "text" }),
    ];
    const result = filterSources(sources, { type: "all", status: "all", scanStatus: "clean" });
    expect(result.map((s) => s.id)).toEqual(["s1"]);
  });

  it("combines type and status filters conjunctively", () => {
    const sources = [
      makeSource({ id: "s1", source_type: "file", status: "failed", file: makeFile() }),
      makeSource({ id: "s2", source_type: "file", status: "active", file: makeFile() }),
      makeSource({ id: "s3", source_type: "text", status: "failed" }),
    ];
    const result = filterSources(sources, { type: "file", status: "failed" });
    expect(result.map((s) => s.id)).toEqual(["s1"]);
  });

  it("on an empty list returns an empty list, not undefined", () => {
    const result = filterSources([], { type: "all", status: "all" });
    expect(result).toEqual([]);
    expect(result).not.toBeUndefined();
  });

  // Falsy-vs-null trap (EXP-0008): byte_size 0 is a legitimate value and must not be treated
  // as "no file" by any filter predicate.
  it("keeps a zero-byte file source when filtering by type 'file'", () => {
    const sources = [makeSource({ id: "s1", source_type: "file", file: makeFile({ byte_size: 0 }) })];
    const result = filterSources(sources, { type: "file", status: "all" });
    expect(result.map((s) => s.id)).toEqual(["s1"]);
  });
});

// Review fix (post-0013.2): SourceFilters.tsx let the scan filter go stale — changing type away
// from "file" left `scanStatus` set (e.g. "flagged") but hidden from view, so a source that
// happened to still match it (or, worse, didn't) would be silently mis-filtered with no visible
// control explaining why. `setSourceTypeFilter` is the single place that changes `type` is
// applied through, so it can never be forgotten by a call site.
describe("setSourceTypeFilter", () => {
  it("resets scanStatus to 'all' when the new type is not 'file'", () => {
    const filters = { type: "file" as const, status: "all" as const, scanStatus: "flagged" as const };
    expect(setSourceTypeFilter(filters, "all")).toEqual({ type: "all", status: "all", scanStatus: "all" });
    expect(setSourceTypeFilter(filters, "text")).toEqual({ type: "text", status: "all", scanStatus: "all" });
    expect(setSourceTypeFilter(filters, "qa")).toEqual({ type: "qa", status: "all", scanStatus: "all" });
  });

  it("keeps the existing scanStatus when the new type is 'file'", () => {
    const filters = { type: "all" as const, status: "all" as const, scanStatus: "flagged" as const };
    expect(setSourceTypeFilter(filters, "file")).toEqual({ type: "file", status: "all", scanStatus: "flagged" });
  });

  // Reproduction named in review: type=file, scan=flagged, type=all -> must not filter by scan.
  // Exercised end to end through filterSources, not just against the returned filter object, so
  // a regression that resets the value but leaves filterSources still reading a stale field
  // would still fail this.
  it("a stale scan filter never survives a type change away from 'file' (end to end)", () => {
    const sources = [
      makeSource({ id: "s1", source_type: "file", file: makeFile({ scan_status: "flagged" }) }),
      makeSource({ id: "s2", source_type: "file", file: makeFile({ scan_status: "clean" }) }),
      makeSource({ id: "s3", source_type: "text" }),
      makeSource({ id: "s4", source_type: "qa" }),
    ];
    const staleFilters = { type: "file" as const, status: "all" as const, scanStatus: "flagged" as const };
    const nextFilters = setSourceTypeFilter(staleFilters, "all");
    const result = filterSources(sources, nextFilters);
    expect(result.map((s) => s.id)).toEqual(["s1", "s2", "s3", "s4"]);
  });
});
