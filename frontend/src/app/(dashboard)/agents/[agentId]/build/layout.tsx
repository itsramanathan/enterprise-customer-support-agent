import { TabNav } from "@/components/nav/TabNav";

const BUILD_TABS = [
  { label: "Instructions", segment: "instructions" },
  { label: "Data sources", segment: "data-sources" },
  { label: "Actions", segment: "actions" },
  { label: "Widgets", segment: "widgets" },
  { label: "Procedures", segment: "procedures" },
  { label: "Suggestions", segment: "suggestions" },
];

export default async function BuildLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const basePath = `/agents/${agentId}/build`;

  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Build</h1>
        <p className="page-header__description">
          Teach this agent your company&apos;s knowledge and behavior.
        </p>
      </div>
      <TabNav basePath={basePath} tabs={BUILD_TABS} />
      {children}
    </main>
  );
}
