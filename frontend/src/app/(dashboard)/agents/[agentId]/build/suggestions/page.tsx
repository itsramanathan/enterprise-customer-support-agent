import { ComingNextState } from "@/components/states/ComingNextState";

export default function BuildSuggestionsPage() {
  return (
    <ComingNextState
      title="Suggestions"
      description="Corrective Q&A drafts created from 'Revise Answer' on weak production conversations, ready for review before they retrain the agent."
      phase="Phase 5 (activity, feedback, and the improvement loop)"
    />
  );
}
