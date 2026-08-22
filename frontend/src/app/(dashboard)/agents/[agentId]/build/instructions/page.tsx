import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { ErrorState } from "@/components/states/ErrorState";
import { ApiError, AgentConfigVersion } from "@/lib/types";
import { InstructionsForm } from "./InstructionsForm";

const DEFAULT_DRAFT: Pick<
  AgentConfigVersion,
  "id" | "workspace_id" | "agent_id" | "version_number" | "status" | "instructions" | "model_id" | "temperature" | "guardrails" | "created_by" | "created_at" | "published_at"
> = {
  id: "",
  workspace_id: "",
  agent_id: "",
  version_number: 0,
  status: "draft",
  instructions: "",
  model_id: "",
  // Contract default (docs/specs/phase1-contracts.md §4: `temperature numeric(3,2) not null
  // default 0.20`) — used only when this agent has no draft row yet.
  temperature: 0.2,
  guardrails: {},
  created_by: "",
  created_at: "",
  published_at: null,
};

export default async function BuildInstructionsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;

  // Data fetching is kept out of the JSX so a thrown ApiError/ApiUnreachableError is caught
  // here rather than surfacing as an uncaught render error (eslint react-hooks/error-boundaries).
  let loaded: { draft: AgentConfigVersion; active: AgentConfigVersion | null; canPublish: boolean };
  try {
    const workspace = await getCurrentWorkspace();
    const activeResult = await apiClient.getAgentConfig(workspace.id, agentId);

    // The contract does not specify whether every agent already has a draft row (§4/§6) — a
    // freshly created agent may not. Treat "no draft yet" as an editable blank form seeded
    // from the active published version (or contract defaults), rather than a hard failure.
    const draft = await apiClient
      .getDraftConfig(workspace.id, agentId)
      .then((result) => result.config)
      .catch((error: unknown) => {
        if (error instanceof ApiError && error.code === "not_found") {
          const active = activeResult.config;
          return active
            ? { ...active, id: "", status: "draft" as const, published_at: null }
            : { ...DEFAULT_DRAFT, agent_id: agentId, workspace_id: workspace.id };
        }
        throw error;
      });

    loaded = {
      draft,
      active: activeResult.config,
      canPublish: workspace.role === "admin" || workspace.role === "owner",
    };
  } catch (error) {
    return <ErrorState error={error} />;
  }

  return (
    <div className="build-instructions">
      <InstructionsForm
        agentId={agentId}
        draft={loaded.draft}
        active={loaded.active}
        canPublish={loaded.canPublish}
      />
    </div>
  );
}
