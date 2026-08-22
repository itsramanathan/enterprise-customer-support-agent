import { ComingNextState } from "@/components/states/ComingNextState";

export default function BuildActionsPage() {
  return (
    <ComingNextState
      title="Actions"
      description="Define server actions this agent can call — schema, endpoint reference, response projection, and channel availability."
      phase="Phase 6 (actions, procedures, approvals, and human handoff)"
    />
  );
}
