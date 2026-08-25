import { AgentConfigStatus } from "./types";

/**
 * Decides how to describe an agent's "is this live" state on the Agents list.
 *
 * Archive deliberately keeps `active_version_id` on the row so restore can bring the agent
 * back exactly as it was (docs/specs/phase1-contracts.md §4) — so `active_version_number`
 * being non-null is NOT evidence anything is currently serving. Only `status === "published"`
 * means that. This must be the single place that decision is made; render call sites should
 * defer to it rather than re-deriving "Live" from the pointer alone.
 */
export function describeAgentLiveStatus(agent: {
  status: AgentConfigStatus;
  active_version_number: number | null;
}): string {
  if (agent.status === "published" && agent.active_version_number != null) {
    return `Live: v${agent.active_version_number}`;
  }
  if (agent.status === "archived") {
    return agent.active_version_number != null
      ? `Archived (was v${agent.active_version_number})`
      : "Archived";
  }
  return "Not published";
}
