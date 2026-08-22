import { ComingNextState } from "@/components/states/ComingNextState";

export default function BuildProceduresPage() {
  return (
    <ComingNextState
      title="Procedures"
      description="Multi-step, conditionally-branching flows with variables and action references — at most one procedure runs per conversation turn."
      phase="Phase 6 (actions, procedures, approvals, and human handoff)"
    />
  );
}
