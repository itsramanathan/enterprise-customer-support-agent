import { AgentConfigVersion, DraftConfigDefaults } from "./types";

/**
 * GET .../config/draft returns `{"config": null, "defaults": {...}}` when the agent has no
 * draft row yet — a read must not write, so the backend never materializes one to answer a
 * GET (docs/specs/phase1-contracts.md §6). The backend always supplies `defaults`; this is
 * just `config ?? defaults`, wrapped with the row scaffolding (id, version_number, timestamps)
 * the editor needs to treat a not-yet-saved draft the same shape as a real one. It never
 * invents business defaults (temperature, model_id, guardrails) itself.
 */
export function resolveDraftConfig(
  draft: AgentConfigVersion | null,
  defaults: DraftConfigDefaults,
  context: { agentId: string; workspaceId: string },
): AgentConfigVersion {
  if (draft) return draft;

  return {
    id: "",
    workspace_id: context.workspaceId,
    agent_id: context.agentId,
    version_number: 0,
    status: "draft",
    created_by: "",
    created_at: "",
    published_at: null,
    ...defaults,
  };
}
