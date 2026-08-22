import { ComingNextState } from "@/components/states/ComingNextState";

export default function HelpdeskPage() {
  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Helpdesk</h1>
      </div>
      <ComingNextState
        title="Ticket inbox"
        description="Tickets, assignment, status, notes, replies, and an exclusive human takeover lease that pauses AI replies without losing conversation context."
        phase="Phase 6 (actions, procedures, approvals, and human handoff)"
      />
    </main>
  );
}
