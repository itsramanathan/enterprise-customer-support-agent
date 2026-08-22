import { AgentConfigVersion } from "./types";

/**
 * True when `draft`'s content would change served behavior if published right now, compared
 * to `active` (the currently-live version, or null if nothing has ever been published).
 *
 * Pure and side-effect-free on purpose: the Build > Instructions UI must derive its
 * "unpublished changes" badge from this, never from revalidation timing, so it structurally
 * cannot leak into the separately-sourced "Active published: vN" banner
 * (docs/specs/phase1-contracts.md §4, §8 QA assertion 2).
 */
export function hasUnpublishedChanges(
  draft: AgentConfigVersion,
  active: AgentConfigVersion | null,
): boolean {
  if (!active) return true;
  return (
    draft.instructions !== active.instructions ||
    draft.model_id !== active.model_id ||
    draft.temperature !== active.temperature ||
    JSON.stringify(draft.guardrails) !== JSON.stringify(active.guardrails)
  );
}
