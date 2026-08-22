import { ComingNextState } from "@/components/states/ComingNextState";

export default function IntegrationsPage() {
  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Integrations</h1>
      </div>
      <ComingNextState
        title="Connected systems"
        description="Encrypted credential references for outbound integrations (helpdesk, CRM, and custom action targets), managed through the integration credential vault."
        phase="Phase 6 (actions, procedures, approvals, and human handoff)"
      />
    </main>
  );
}
