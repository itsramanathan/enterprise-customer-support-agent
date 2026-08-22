import { ComingNextState } from "@/components/states/ComingNextState";

export default function PlaygroundPreviewPage() {
  return (
    <ComingNextState
      title="Conversation preview"
      description="A live, customer-facing preview of this agent will render here once the grounded conversation runtime (model gateway, retrieval, streaming) exists."
      phase="Phase 3 (playground and grounded conversation runtime)"
    />
  );
}
