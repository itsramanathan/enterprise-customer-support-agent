import { SourceListFilters } from "./types";

/**
 * URL <-> `SourceListFilters` (docs/specs/phase2-contracts.md §16.3, TASK-0016) round-trip.
 * Pure module — no jsdom / @testing-library in this project (knowledge-source-display.ts:99-104)
 * — following `lib/knowledge-file-filters.ts`'s shape (TASK-0016.5 brief §1). The two modules
 * cover DIFFERENT filter surfaces and are not interchangeable: `knowledge-file-filters.ts` is
 * TASK-0013's client-side view filter (type/status/scanStatus, applied over an already-fetched
 * page); this module is TASK-0016's ?q=&source_type=&status= filter, which the SERVER applies
 * (page.tsx passes the parsed result straight to `apiClient.listSources`'s `filters` argument —
 * this module never filters a source list itself).
 *
 * "Absent means no filter — not an empty string in the query" (brief §1): every function here
 * keeps that distinction. `parseSourceListFilters` omits a key entirely rather than setting it
 * to `""`, and `sourceListFiltersToSearchParams` never emits a param for an unset field.
 */

export const SOURCE_QUERY_MAX_LENGTH = 200;

export const SOURCE_TYPE_FILTER_VALUES = ["text", "qa", "file", "url"] as const;
export const SOURCE_STATUS_FILTER_VALUES = ["active", "disabled", "never_trained"] as const;

// Next.js `page.tsx` receives `searchParams` as a plain object whose values may be a string, an
// array of strings (a repeated query key), or absent — not a `URLSearchParams` instance. This
// module accepts either shape so the same parser serves both the server component (page.tsx)
// and a client-side `URLSearchParams` built from `window.location` or `usePathname`/router state.
export type SourceListFilterSearchParams =
  | URLSearchParams
  | Record<string, string | string[] | undefined>;

function readParam(searchParams: SourceListFilterSearchParams, key: string): string | undefined {
  if (searchParams instanceof URLSearchParams) {
    return searchParams.get(key) ?? undefined;
  }
  const value = searchParams[key];
  if (Array.isArray(value)) {
    // A repeated query key (?q=a&q=b) takes the first occurrence — the same "first wins" rule
    // as everywhere else a caller could supply a value twice, rather than silently concatenating
    // or picking the last one.
    return value[0];
  }
  return value;
}

/** True once `q` is longer than the server's bound (`test_q_longer_than_the_bound_is_refused`).
 * Used by the search input to enforce the SAME bound client-side, per brief §1: "a person never
 * sends a request that will 422." */
export function isSourceQueryTooLong(q: string): boolean {
  return q.length > SOURCE_QUERY_MAX_LENGTH;
}

/**
 * Parses `{q, source_type, status}` off a URL (or a Next.js `searchParams` object) into a
 * `SourceListFilters`. Fail-closed on the two closed vocabularies: an unrecognised
 * `source_type`/`status` value is treated as ABSENT (never stored, never forwarded to the
 * server as an invalid value that would 422) — this mirrors the server's own closed-vocabulary
 * validation without duplicating it as a second authority; a value this parser doesn't
 * recognise simply doesn't reach the API call, so the worst case is "filter silently not
 * applied" rather than "filter request fails."
 *
 * `q` is defensively clamped to `SOURCE_QUERY_MAX_LENGTH` here — a hand-edited or bookmarked
 * URL can carry an over-length value the input control's own `maxLength` never had a chance to
 * enforce; without this clamp that value would reach `apiClient.listSources` and get a 422 from
 * a page load the visitor didn't type. The server itself still refuses an over-length `q` it
 * receives directly (never truncates) — this clamp is this module's own defence, not a
 * relaxation of that rule.
 */
export function parseSourceListFilters(searchParams: SourceListFilterSearchParams): SourceListFilters {
  const filters: SourceListFilters = {};

  const q = readParam(searchParams, "q");
  if (q) {
    filters.q = q.length > SOURCE_QUERY_MAX_LENGTH ? q.slice(0, SOURCE_QUERY_MAX_LENGTH) : q;
  }

  const sourceType = readParam(searchParams, "source_type");
  if (sourceType && (SOURCE_TYPE_FILTER_VALUES as readonly string[]).includes(sourceType)) {
    filters.source_type = sourceType as SourceListFilters["source_type"];
  }

  const status = readParam(searchParams, "status");
  if (status && (SOURCE_STATUS_FILTER_VALUES as readonly string[]).includes(status)) {
    filters.status = status as SourceListFilters["status"];
  }

  return filters;
}

/** The inverse of `parseSourceListFilters` — builds the query string a filtered view's URL
 * carries, so the view is linkable and survives a reload (brief §1). */
export function sourceListFiltersToSearchParams(filters: SourceListFilters): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.q) {
    params.set("q", filters.q);
  }
  if (filters.source_type) {
    params.set("source_type", filters.source_type);
  }
  if (filters.status) {
    params.set("status", filters.status);
  }
  return params;
}

/** Whether any filter is currently applied — used to choose between the first-run empty state
 * and the "no sources match this search" one (brief §2), since both can present as an empty
 * `initialSources` list and only this distinguishes them. */
export function hasActiveSourceListFilters(filters: SourceListFilters): boolean {
  return Boolean(filters.q || filters.source_type || filters.status);
}
