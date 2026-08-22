import { TabNav } from "@/components/nav/TabNav";
import { PLAYGROUND_TABS } from "@/components/nav/agent-nav";

export default async function PlaygroundLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const basePath = `/agents/${agentId}/playground`;

  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Playground</h1>
        <p className="page-header__description">
          Preview and tune how this agent behaves on each channel before publishing.
        </p>
        <div className="page-header__actions">
          <button type="button" className="button button--primary" disabled title="Deployment arrives with the Phase 4 website channel">
            Deploy
          </button>
        </div>
      </div>
      <TabNav basePath={basePath} tabs={PLAYGROUND_TABS} />
      {children}
    </main>
  );
}
