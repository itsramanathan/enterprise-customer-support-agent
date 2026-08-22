import Link from "next/link";
import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { EmptyState } from "@/components/states/EmptyState";
import { ErrorState } from "@/components/states/ErrorState";
import { AgentRowActions } from "./AgentRowActions";
import { CreateAgentForm } from "./CreateAgentForm";

export default async function AgentsPage() {
  // Caught here (not left to error.tsx) so the ApiError's request_id survives the
  // server-to-client boundary — Next.js strips custom Error properties from thrown errors.
  let agents;
  let workspaceName: string;
  try {
    const workspace = await getCurrentWorkspace();
    workspaceName = workspace.name;
    ({ agents } = await apiClient.listAgents(workspace.id));
  } catch (error) {
    return (
      <main className="dashboard-main">
        <ErrorState error={error} />
      </main>
    );
  }

  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Agents</h1>
        <p className="page-header__description">Workspace: {workspaceName}</p>
      </div>

      <CreateAgentForm />

      {agents.length === 0 ? (
        <EmptyState
          title="No agents yet"
          description="Create your first AI support agent to start building instructions, adding knowledge, and testing conversations in the Playground."
        />
      ) : (
        <ul className="agent-grid">
          {agents.map((agent) => (
            <li key={agent.id}>
              <Link href={`/agents/${agent.id}`} className="agent-card">
                <p className="agent-card__name">{agent.name}</p>
                <p className="agent-card__status">{agent.status}</p>
                <p className="agent-card__version">
                  {agent.active_version_number != null
                    ? `Live: v${agent.active_version_number}`
                    : "Not published"}
                </p>
              </Link>
              <AgentRowActions agentId={agent.id} agentName={agent.name} status={agent.status} />
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
