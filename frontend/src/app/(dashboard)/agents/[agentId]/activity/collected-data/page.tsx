import { ComingNextState } from "@/components/states/ComingNextState";

export default function ActivityCollectedDataPage() {
  return (
    <ComingNextState
      title="Collected data"
      description="Structured data an action collected from a customer during a conversation (e.g. order number, preferred contact time)."
      phase="Phase 6 (actions, procedures, approvals, and human handoff)"
    />
  );
}
