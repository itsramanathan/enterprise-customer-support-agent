import { apiClient } from "@/lib/api-client";
import { DEMO_WORKSPACE_ID } from "@/lib/workspace";
import { EmptyState } from "@/components/states/EmptyState";
import { ErrorState } from "@/components/states/ErrorState";

export default async function PlaygroundOverviewPage({ params }: { params: Promise<{ agentId: string }> }) {
  const { agentId } = await params;

  let config;
  try {
    ({ config } = await apiClient.getAgentConfig(DEMO_WORKSPACE_ID, agentId));
  } catch (error) {
    return <ErrorState error={error} />;
  }

  if (!config) {
    return (
      <EmptyState
        title="No published configuration"
        description="This agent has no published version yet. Configure instructions, guardrails, and the model in Build > Instructions, then publish before testing it here."
        action={{ label: "Go to Build > Instructions", href: `/agents/${agentId}/build/instructions` }}
      />
    );
  }

  return (
    <dl className="agent-card">
      <dt>Model</dt>
      <dd>
        {config.model_config.provider} / {config.model_config.model}
      </dd>
      <dt>Temperature</dt>
      <dd>{config.model_config.temperature}</dd>
      <dt>Published version</dt>
      <dd>{config.version}</dd>
    </dl>
  );
}
