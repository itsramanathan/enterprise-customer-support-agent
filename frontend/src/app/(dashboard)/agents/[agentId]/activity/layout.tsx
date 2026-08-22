import { TabNav } from "@/components/nav/TabNav";

const ACTIVITY_TABS = [
  { label: "Conversations", segment: "conversations" },
  { label: "Leads", segment: "leads" },
  { label: "Collected data", segment: "collected-data" },
];

export default async function ActivityLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const basePath = `/agents/${agentId}/activity`;

  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Activity</h1>
        <p className="page-header__description">
          What customers experienced, so the team can review and improve it.
        </p>
      </div>
      <TabNav basePath={basePath} tabs={ACTIVITY_TABS} />
      {children}
    </main>
  );
}
