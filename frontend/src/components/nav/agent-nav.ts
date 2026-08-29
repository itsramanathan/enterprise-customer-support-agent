// Single source of truth for the agent-scoped navigation tree (§2 authenticated dashboard anatomy).
// AgentSidebar and TabNav both render from this so the IA can't drift between components.

export interface NavItem {
  label: string;
  segment: string;
  disabled?: boolean;
}

export interface NavGroup {
  label: string;
  segment: string;
  children?: NavItem[];
}

export const AGENT_NAV: NavGroup[] = [
  { label: "Backstage", segment: "backstage" },
  { label: "Playground", segment: "playground" },
  {
    label: "Build",
    segment: "build",
    children: [
      { label: "Instructions", segment: "instructions" },
      { label: "Data sources", segment: "data-sources" },
      { label: "Actions", segment: "actions" },
      { label: "Widgets", segment: "widgets" },
      { label: "Procedures", segment: "procedures" },
      { label: "Suggestions", segment: "suggestions" },
    ],
  },
  {
    label: "Activity",
    segment: "activity",
    children: [
      { label: "Conversations", segment: "conversations" },
      { label: "Leads", segment: "leads" },
      { label: "Collected data", segment: "collected-data" },
    ],
  },
  {
    label: "Analytics",
    segment: "analytics",
    children: [
      { label: "Chats", segment: "chats" },
      { label: "Topics", segment: "topics" },
      { label: "Sentiment", segment: "sentiment" },
    ],
  },
  { label: "Contacts", segment: "contacts" },
  { label: "Channels", segment: "channels" },
  { label: "Integrations", segment: "integrations" },
  { label: "Helpdesk", segment: "helpdesk" },
  {
    label: "Settings",
    segment: "settings",
    children: [
      { label: "General", segment: "general" },
      { label: "Voice", segment: "voice" },
      { label: "Email", segment: "email" },
      { label: "Security", segment: "security" },
      { label: "Webhooks", segment: "webhooks" },
      { label: "Notifications", segment: "notifications" },
      { label: "Storage", segment: "storage" },
    ],
  },
];

export const PLAYGROUND_TABS: NavItem[] = [
  { label: "Overview", segment: "overview" },
  { label: "Display", segment: "display" },
  { label: "Voice", segment: "voice" },
  { label: "Actions", segment: "actions" },
  { label: "Preview", segment: "preview" },
];
