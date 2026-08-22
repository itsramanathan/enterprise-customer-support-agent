import { TabNav } from "@/components/nav/TabNav";

const ANALYTICS_TABS = [
  { label: "Chats", segment: "chats" },
  { label: "Topics", segment: "topics" },
  { label: "Sentiment", segment: "sentiment" },
];

export default async function AnalyticsLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const basePath = `/agents/${agentId}/analytics`;

  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Analytics</h1>
        <p className="page-header__description">Volume, topics, and sentiment across conversations.</p>
      </div>
      <TabNav basePath={basePath} tabs={ANALYTICS_TABS} />
      {children}
    </main>
  );
}
