import { ComingNextState } from "@/components/states/ComingNextState";

export default function PlaygroundActionsPage() {
  return (
    <ComingNextState
      title="Action availability"
      description="Which actions this channel may call, and whether they require an approval step, is configured here once action definitions exist."
      phase="Phase 6 (actions, procedures, approvals)"
    />
  );
}
