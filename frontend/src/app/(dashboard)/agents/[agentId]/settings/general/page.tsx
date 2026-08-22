import { ComingNextState } from "@/components/states/ComingNextState";

export default function SettingsGeneralPage() {
  return (
    <ComingNextState
      title="General"
      description="Agent name, timezone, and workspace membership/roles."
      phase="Phase 1 (workspace, users, agents, and safe configuration)"
    />
  );
}
