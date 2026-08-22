import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { AgentSidebar } from "@/components/nav/AgentSidebar";

export default async function AgentLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;

  // The sidebar must render even when the agent lookup fails, so a builder can still reach
  // Settings/Channels/etc rather than being stuck on a dead-end error page. Fall back to the
  // id itself as the display name.
  const agentName = await getCurrentWorkspace()
    .then((workspace) => apiClient.getAgent(workspace.id, agentId))
    .then((result) => result.agent.name)
    .catch(() => agentId);

  return (
    <>
      <AgentSidebar agentId={agentId} agentName={agentName} />
      {children}
    </>
  );
}
