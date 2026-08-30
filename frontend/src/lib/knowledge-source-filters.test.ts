import { describe, expect, it } from "vitest";
import {
  hasActiveSourceListFilters,
  isSourceQueryTooLong,
  parseSourceListFilters,
  SOURCE_QUERY_MAX_LENGTH,
  sourceListFiltersToSearchParams,
} from "./knowledge-source-filters";
import { SourceListFilters } from "./types";

// Pure-function tests, no DOM (this project has no jsdom/@testing-library — see
// knowledge-source-display.ts:99-104), matching knowledge-file-filters.test.ts's shape.
// `lib/knowledge-file-filters.ts` is the existing precedent this module's structure follows
// (TASK-0016.5 brief §1); the domains differ (that module is TASK-0013's client-side view
// filter, this one is TASK-0016 §16.3's server-side ?q=&source_type=&status= filter, whose
// URL round-trip and 200-char bound this file is responsible for).

describe("parseSourceListFilters / sourceListFiltersToSearchParams round-trip", () => {
  it("round-trips a fully populated filter through URLSearchParams", () => {
    const filters: SourceListFilters = { q: "refund", source_type: "url", status: "active" };
    const params = sourceListFiltersToSearchParams(filters);
    expect(parseSourceListFilters(params)).toEqual(filters);
  });

  it("an absent filter is OMITTED from the object, never present as an empty string", () => {
    const params = sourceListFiltersToSearchParams({});
    expect(params.toString()).toBe("");
    const parsed = parseSourceListFilters(params);
    expect(parsed).toEqual({});
    expect("q" in parsed).toBe(false);
    expect("source_type" in parsed).toBe(false);
    expect("status" in parsed).toBe(false);
  });

  it("parses from a plain searchParams-like object (Next.js page.tsx shape), not just URLSearchParams", () => {
    const parsed = parseSourceListFilters({ q: "invoice", source_type: "file", status: "disabled" });
    expect(parsed).toEqual({ q: "invoice", source_type: "file", status: "disabled" });
  });

  it("a Next.js searchParams value that arrives as a string[] takes the first entry", () => {
    const parsed = parseSourceListFilters({ q: ["first", "second"] });
    expect(parsed.q).toBe("first");
  });

  it("an unrecognised source_type or status value is treated as absent, not stored verbatim", () => {
    const parsed = parseSourceListFilters({ source_type: "bogus", status: "bogus" });
    expect(parsed).toEqual({});
  });

  it("every closed-vocabulary source_type value round-trips", () => {
    for (const value of ["text", "qa", "file", "url"] as const) {
      expect(parseSourceListFilters({ source_type: value })).toEqual({ source_type: value });
    }
  });

  it("every closed-vocabulary status value round-trips", () => {
    for (const value of ["active", "disabled", "never_trained"] as const) {
      expect(parseSourceListFilters({ status: value })).toEqual({ status: value });
    }
  });

  it("an empty-string q in the URL is treated as absent, not an active empty-string filter", () => {
    expect(parseSourceListFilters({ q: "" })).toEqual({});
  });
});

describe("the 200-character q bound", () => {
  it("isSourceQueryTooLong is false at exactly the bound and true just above it", () => {
    expect(isSourceQueryTooLong("a".repeat(SOURCE_QUERY_MAX_LENGTH))).toBe(false);
    expect(isSourceQueryTooLong("a".repeat(SOURCE_QUERY_MAX_LENGTH + 1))).toBe(true);
  });

  it("parseSourceListFilters clamps an over-length q from a hand-edited URL, defensively", () => {
    const overlong = "a".repeat(SOURCE_QUERY_MAX_LENGTH + 50);
    const parsed = parseSourceListFilters({ q: overlong });
    expect(parsed.q).toHaveLength(SOURCE_QUERY_MAX_LENGTH);
    expect(parsed.q).toBe("a".repeat(SOURCE_QUERY_MAX_LENGTH));
  });
});

describe("hasActiveSourceListFilters", () => {
  it("is false for an empty filter object", () => {
    expect(hasActiveSourceListFilters({})).toBe(false);
  });

  it("is true when any single field is set", () => {
    expect(hasActiveSourceListFilters({ q: "x" })).toBe(true);
    expect(hasActiveSourceListFilters({ source_type: "url" })).toBe(true);
    expect(hasActiveSourceListFilters({ status: "never_trained" })).toBe(true);
  });
});
