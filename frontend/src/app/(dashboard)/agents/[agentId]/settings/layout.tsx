import { TabNav } from "@/components/nav/TabNav";

const SETTINGS_TABS = [
  { label: "General", segment: "general" },
  { label: "Voice", segment: "voice" },
  { label: "Email", segment: "email" },
  { label: "Security", segment: "security" },
  { label: "Webhooks", segment: "webhooks" },
  { label: "Notifications", segment: "notifications" },
  { label: "Storage", segment: "storage" },
];

export default async function SettingsLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const basePath = `/agents/${agentId}/settings`;

  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Settings</h1>
      </div>
      <TabNav basePath={basePath} tabs={SETTINGS_TABS} />
      {children}
    </main>
  );
}
