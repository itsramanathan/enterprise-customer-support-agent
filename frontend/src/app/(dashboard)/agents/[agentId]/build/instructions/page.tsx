import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { ErrorState } from "@/components/states/ErrorState";
import { AgentConfigVersion } from "@/lib/types";
import { resolveDraftConfig } from "@/lib/draft-config";
import { InstructionsForm } from "./InstructionsForm";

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
    const [activeResult, draftResult] = await Promise.all([
      apiClient.getAgentConfig(workspace.id, agentId),
      apiClient.getDraftConfig(workspace.id, agentId),
    ]);

    // GET .../config/draft returns {config: null, defaults: {...}} when the agent has no
    // draft row yet — not 404 (docs/specs/phase1-contracts.md §6: a read must not write, and
    // "no draft yet" is the normal state of a freshly created agent). `defaults` is always
    // backend-supplied; resolveDraftConfig only renders config ?? defaults, it never
    // fabricates a model_id or duplicates the temperature/guardrails defaults itself.
    loaded = {
      draft: resolveDraftConfig(draftResult.config, draftResult.defaults, {
        agentId,
        workspaceId: workspace.id,
      }),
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
