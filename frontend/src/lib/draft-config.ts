import { AgentConfigVersion } from "./types";

// docs/specs/phase1-contracts.md §4 defaults, used only when an agent has neither a draft
// row nor an active published version yet.
const CONTRACT_DEFAULTS: Pick<AgentConfigVersion, "instructions" | "model_id" | "temperature" | "guardrails"> = {
  instructions: "",
  model_id: "",
  temperature: 0.2,
  guardrails: {},
};

/**
 * GET .../config/draft returns `{"config": null}` when the agent has no draft row yet — a
 * read must not write, so the backend never materializes one just to answer a GET (§6). This
 * seeds the SAME behavior client-side for the *editor's initial state*: fork the active
 * published version's content when one exists, otherwise the §4 defaults. Nothing here calls
 * the API — the real draft row is only created when the user actually saves, via
 * PUT .../config/draft.
 */
export function resolveDraftConfig(
  draft: AgentConfigVersion | null,
  active: AgentConfigVersion | null,
  context: { agentId: string; workspaceId: string },
): AgentConfigVersion {
  if (draft) return draft;

  const seed = active
    ? {
        instructions: active.instructions,
        model_id: active.model_id,
        temperature: active.temperature,
        guardrails: active.guardrails,
      }
    : CONTRACT_DEFAULTS;

  return {
    id: "",
    workspace_id: context.workspaceId,
    agent_id: context.agentId,
    version_number: 0,
    status: "draft",
    created_by: "",
    created_at: "",
    published_at: null,
    ...seed,
  };
}
