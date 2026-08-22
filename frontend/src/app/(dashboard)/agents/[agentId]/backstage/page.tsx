import { ComingNextState } from "@/components/states/ComingNextState";

export default function BackstagePage() {
  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Backstage</h1>
      </div>
      <ComingNextState
        title="Backstage is disabled"
        description="Backstage is a natural-language operator copilot for analytics, knowledge, configuration, actions, and deployment, with a review-and-approve step on every mutation. It depends on the Application API and mutation approval contracts, which arrive in later phases."
        phase="a later phase (post-Phase 3)"
      />
    </main>
  );
}
