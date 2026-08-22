import { ComingNextState } from "@/components/states/ComingNextState";

export default function BuildInstructionsPage() {
  return (
    <ComingNextState
      title="Instructions"
      description="General instructions, guardrails, model choice, and temperature, saved as immutable draft/published configuration versions."
      phase="Phase 1 (workspace, users, agents, and safe configuration)"
    />
  );
}
