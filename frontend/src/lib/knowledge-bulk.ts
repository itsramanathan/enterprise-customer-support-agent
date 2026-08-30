import { BulkResultRow, KnowledgeSource } from "./types";

/**
 * Pure logic for the `POST .../sources:bulk` result (docs/specs/phase2-contracts.md §16.5,
 * TASK-0016). No jsdom / @testing-library in this project — see knowledge-source-display.ts's
 * own note — so this is deliberately UI-framework-free: `BulkActionBar.tsx` renders what this
 * module computes, and this module never touches the DOM.
 *
 * Rules this module encodes (brief §6):
 *  - partial success is the NORMAL case ("12 queued, 3 skipped, 1 not found") and must be
 *    visible, with the backend's per-row `reason` shown verbatim, never re-authored;
 *  - `not_found` renders NEUTRAL copy, identical whether the id was deleted or belongs to
 *    another agent — the backend deliberately makes those indistinguishable
 *    (test_an_out_of_agent_id_is_not_found_and_does_not_fail_the_call) and this module must not
 *    undo that with a more "helpful" message;
 *  - results come back in REQUEST ORDER AFTER DEDUPE, so a caller matches them to rows by id,
 *    never by index — `mapBulkResultsById` is the single place that lookup happens.
 */

export interface BulkResultCounts {
  queued: number;
  disabled: number;
  enabled: number;
  skipped: number;
  not_found: number;
}

export interface BulkResultDisplayRow {
  id: string;
  status: BulkResultRow["status"];
  message: string;
}

export interface BulkResultSummary {
  counts: BulkResultCounts;
  rows: BulkResultDisplayRow[];
}

// Deliberately neutral and identical for both causes the backend collapses into `not_found`
// (a deleted id and an id belonging to another agent) — see this module's own docstring above.
const NOT_FOUND_MESSAGE = "No longer available.";

function messageFor(row: BulkResultRow): string {
  switch (row.status) {
    case "queued":
      return "Queued for training.";
    case "disabled":
      return "Disabled.";
    case "enabled":
      // EXP-0010's serving-pointer class: an enabled source has NO active version and must be
      // trained again (§16.4) — this per-row bulk message says so, the same as the durable
      // row-level notice the board renders (brief §5), so neither channel implies it is serving.
      return "Enabled. It has no active version and must be trained again before it serves results.";
    case "skipped":
      // The backend authors this string (adapters/knowledge/errors.py-style per-row reason,
      // e.g. "a train job is already queued") — rendered verbatim, per brief §4e's rule that no
      // new user-facing error/status string is authored in TypeScript. A missing reason (should
      // not happen per contract, but the wire type marks it optional) falls back to a neutral
      // label rather than fabricating an explanation the backend didn't give.
      return row.reason ?? "Skipped.";
    case "not_found":
      return NOT_FOUND_MESSAGE;
    default:
      return "";
  }
}

export function summarizeBulkResults(results: BulkResultRow[]): BulkResultSummary {
  const counts: BulkResultCounts = { queued: 0, disabled: 0, enabled: 0, skipped: 0, not_found: 0 };
  const rows: BulkResultDisplayRow[] = results.map((row) => {
    counts[row.status] += 1;
    return { id: row.id, status: row.status, message: messageFor(row) };
  });
  return { counts, rows };
}

/**
 * Maps `results` (in request order, after dedupe — §16.5) by id, so a caller can resolve EVERY
 * id it originally selected — including a repeated one, and including one the deduped response
 * is shorter than what was sent — to the correct row rather than the correct INDEX. Passing the
 * original (possibly duplicated) selection through `ids.map((id) => byId.get(id))` is the
 * intended usage; an id absent from `results` (should not happen for a well-formed request, but
 * this function does not assume it) resolves to `undefined`, never to a neighbouring row.
 */
export function mapBulkResultsById(results: BulkResultRow[]): Map<string, BulkResultRow> {
  const map = new Map<string, BulkResultRow>();
  for (const row of results) {
    map.set(row.id, row);
  }
  return map;
}

/**
 * The typed bulk-disable confirmation gate (brief §4, plan §8.2): the person must type the
 * EXACT count being disabled, not merely acknowledge a warning. A usability guard only — never
 * a security control, the API is reachable directly and every server-side rule is proven
 * independently of it (risk.yaml's `typed bulk-disable confirmation count` trust-input row).
 *
 * Accepts surrounding whitespace (a person's typed input is not expected to be trimmed for
 * them by a browser); accepts only a plain, non-negative integer string — no leading zeros
 * (`"07"` for `7` is rejected: it did not reproduce what the person read, it reproduced
 * something that merely evaluates to it), no trailing text ("7 sources"), no spelled-out
 * numbers. Empty or whitespace-only input never confirms.
 */
export function isTypedBulkDisableCountConfirmed(input: string, expectedCount: number): boolean {
  const trimmed = input.trim();
  if (trimmed === "") {
    return false;
  }
  if (!/^(0|[1-9]\d*)$/.test(trimmed)) {
    return false;
  }
  return Number(trimmed) === expectedCount;
}

/**
 * True only for a source that has GENUINELY been re-enabled after having served before — the
 * "must be trained AGAIN" case (§16.4, EXP-0010's serving-pointer class). Drives the durable,
 * row-associated notice `SourcesBoard.tsx` renders next to a source with no active version.
 *
 * Bug fix (found by .7's headed run, task/0016-5fix): the first version of this predicate
 * (`disabled_at === null && needsTraining(source)`, private to `SourcesBoard.tsx`) also fired on
 * a brand-new source that has never been disabled — a freshly created source's first version is
 * staged/inactive by design (`needsTraining` is true from creation, before any training has ever
 * run), so every new url source showed a "re-enabled, must train again" notice it had no
 * business showing.
 *
 * The wire carries no dedicated "was just re-enabled" flag, so `disabled_at`, `active_version`
 * and `latest_version` alone cannot tell a brand-new staged source apart from a re-enabled one —
 * both have `active_version: null` and a non-null `latest_version`. `latest_job` closes the gap.
 * `active_version_id` has exactly two writers (INV-KNOW-0002, TASK-0016 endgame carryforward
 * item 1a): `activate_version`, guarded by `disabled_at IS NULL`, which only ever SETS it to a
 * non-null id; and `enable_source`, guarded by `disabled_at IS NOT NULL`, the only writer that
 * ever CLEARS it back to null. A currently-non-disabled source can therefore reach
 * `active_version: null` in exactly two ways: it has never been activated at all (no version has
 * ever succeeded training), or it WAS activated, then disabled, then re-enabled (its `latest_job`
 * still reports the "succeeded" run from before it was disabled — enabling never touches
 * `latest_job`). Requiring `latest_job?.status === "succeeded"` alongside "no active version, not
 * disabled" selects only the second case.
 *
 * Known residual imprecision, accepted rather than hidden: if a source's LAST job before being
 * disabled was a FAILED retrain (rather than its original successful one), `latest_job.status`
 * reads "failed" even though the source did serve earlier under an older version — this
 * predicate then misses that case (a false negative: no notice shown) rather than mislabelling
 * it. That is a strictly smaller defect than the one being fixed here (a false positive on every
 * untouched new source), and the core EXP-0010 guarantee — never badge a source with no active
 * version as "active" — does not depend on this predicate; it is enforced by the
 * backend-derived `source.status` alone. This notice is a supplementary courtesy on top of that
 * guarantee, not a substitute for it.
 */
export function needsRetrainAfterReenable(source: KnowledgeSource): boolean {
  return (
    source.disabled_at === null &&
    source.active_version === null &&
    source.latest_job?.status === "succeeded"
  );
}
