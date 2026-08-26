import Link from "next/link";
import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { EmptyState } from "@/components/states/EmptyState";
import { ErrorState } from "@/components/states/ErrorState";
import { describeAgentLiveStatus } from "@/lib/agent-status-display";
import { AgentRowActions } from "./AgentRowActions";
import { CreateAgentForm } from "./CreateAgentForm";

// Phase 1 §6 amendment (docs/specs/phase1-contracts.md §6.1): the dashboard opts into the
// paginated surface with a real page size so a workspace that has accumulated agents ships
// a usable page instead of its entire table — see api-client.ts's `listAgents`.
const PAGE_SIZE = 25;

function parsePageNumber(raw: string | string[] | undefined): number {
  const value = Array.isArray(raw) ? raw[0] : raw;
  const parsed = value ? Number.parseInt(value, 10) : 1;
  return Number.isInteger(parsed) && parsed > 0 ? parsed : 1;
}

export default async function AgentsPage({
  searchParams,
}: {
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>;
}) {
  const page = parsePageNumber((await searchParams).page);
  const offset = (page - 1) * PAGE_SIZE;

  // Caught here (not left to error.tsx) so the ApiError's request_id survives the
  // server-to-client boundary — Next.js strips custom Error properties from thrown errors.
  let agents;
  let total: number;
  let workspaceName: string;
  try {
    const workspace = await getCurrentWorkspace();
    workspaceName = workspace.name;
    const response = await apiClient.listAgents(workspace.id, { limit: PAGE_SIZE, offset });
    agents = response.agents;
    total = response.total ?? agents.length;
  } catch (error) {
    return (
      <main className="dashboard-main">
        <ErrorState error={error} />
      </main>
    );
  }

  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const hasPrevious = page > 1;
  const hasNext = offset + agents.length < total;

  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Agents</h1>
        <p className="page-header__description">Workspace: {workspaceName}</p>
      </div>

      <CreateAgentForm />

      {agents.length === 0 ? (
        <EmptyState
          title={page === 1 ? "No agents yet" : "No agents on this page"}
          description={
            page === 1
              ? "Create your first AI support agent to start building instructions, adding knowledge, and testing conversations in the Playground."
              : "There are no agents at this offset. Go back to page 1 to see the full list."
          }
          action={page === 1 ? undefined : { label: "Back to page 1", href: "/agents" }}
        />
      ) : (
        <>
          <ul className="agent-grid">
            {agents.map((agent) => (
              <li key={agent.id}>
                <Link href={`/agents/${agent.id}`} className="agent-card">
                  <p className="agent-card__name">{agent.name}</p>
                  <p className="agent-card__status">{agent.status}</p>
                  <p className="agent-card__version">{describeAgentLiveStatus(agent)}</p>
                </Link>
                <AgentRowActions agentId={agent.id} agentName={agent.name} status={agent.status} />
              </li>
            ))}
          </ul>

          {/* Real links, not buttons wired to client-side handlers — keyboard-reachable
              via Tab, activatable via Enter, and each carries a plain, bookmarkable href.
              A disabled edge (no previous/next page) renders as inert text rather than a
              focusable no-op, matching how CreateAgentForm/AgentRowActions disable controls
              elsewhere in this dashboard. */}
          <nav className="pager" aria-label="Agents pagination">
            {hasPrevious ? (
              <Link href={`/agents?page=${page - 1}`} className="pager__link">
                Previous
              </Link>
            ) : (
              <span className="pager__link pager__link--disabled" aria-disabled="true">
                Previous
              </span>
            )}
            <span className="pager__status">
              Page {page} of {pageCount}
            </span>
            {hasNext ? (
              <Link href={`/agents?page=${page + 1}`} className="pager__link">
                Next
              </Link>
            ) : (
              <span className="pager__link pager__link--disabled" aria-disabled="true">
                Next
              </span>
            )}
          </nav>
        </>
      )}
    </main>
  );
}
