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
 * The wire carries no dedicated "was just re-enabled" flag, so `disabled_at` and `active_version`
 * alone cannot tell a brand-new staged source apart from a re-enabled one — both have
 * `active_version: null`. This predicate looks for EITHER of two stale-but-truthful traces a
 * genuine prior activation leaves behind, neither of which a brand-new source can have:
 *
 * 1. `latest_version.status` is `"active"` or `"superseded"`. `activate_version` is the only
 *    writer that ever sets a version's own `status` to `"active"` (repository.py, the
 *    `UPDATE knowledge_source_versions SET status = 'active' ...` beside the CAS pointer flip),
 *    and demotes a previous one to `"superseded"` when superseding it. `enable_source` NEVER
 *    touches `knowledge_source_versions` — it only clears `knowledge_sources.disabled_at` and
 *    `active_version_id` — so a version that was once activated keeps carrying that status
 *    verbatim after a later disable+enable clears the pointer. A brand-new source's first
 *    version is inserted as `"staged"` and stays `"staged"` until something actually activates
 *    it, so this can never be true for one.
 * 2. `latest_job?.status === "succeeded"`. `active_version_id` has exactly two writers
 *    (INV-KNOW-0002, TASK-0016 endgame carryforward item 1a): `activate_version`, guarded by
 *    `disabled_at IS NULL`, which only ever SETS it to a non-null id (and always follows a
 *    `succeeded` job — same transaction); and `enable_source`, guarded by
 *    `disabled_at IS NOT NULL`, the only writer that ever CLEARS it back to null, and which never
 *    touches `latest_job`. A currently-non-disabled source with `active_version: null` and a
 *    `latest_job` reporting `"succeeded"` was therefore activated at some point and has since
 *    been disabled and re-enabled.
 *
 * Both checks exist because either one alone can be blind to a real re-enable depending on HOW
 * the source reached "active" in the first place — the ordinary product path (train -> activate)
 * sets both fields, but a source seeded directly at the database layer (a fixture that points
 * `active_version_id` at a version without the normal bookkeeping activate_version performs) may
 * set only one, or — if it also skips writing `knowledge_source_versions.status` — neither, which
 * this predicate cannot see through no matter which combination of wire fields it inspects; that
 * is a property of how the row was seeded, not something a purely frontend, wire-level predicate
 * can recover.
 *
 * Known residual imprecision, accepted rather than hidden: a source whose LAST job before being
 * disabled was a FAILED retrain (rather than its original successful one) reads `latest_job` as
 * `"failed"`, but its `latest_version.status` still correctly reads `"active"`/`"superseded"` from
 * the earlier successful activation, so check 1 still catches it — the residual gap is narrower
 * than either check alone. The core EXP-0010 guarantee — never badge a source with no active
 * version as "active" — does not depend on this predicate at all; it is enforced by the
 * backend-derived `source.status` alone. This notice is a supplementary courtesy on top of that
 * guarantee, not a substitute for it.
 */
export function needsRetrainAfterReenable(source: KnowledgeSource): boolean {
  if (source.disabled_at !== null || source.active_version !== null) {
    return false;
  }
  const versionWasEverActive =
    source.latest_version?.status === "active" || source.latest_version?.status === "superseded";
  return versionWasEverActive || source.latest_job?.status === "succeeded";
}
