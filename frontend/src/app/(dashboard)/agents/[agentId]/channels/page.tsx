import { ComingNextState } from "@/components/states/ComingNextState";

export default function ChannelsPage() {
  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Channels</h1>
      </div>
      <ComingNextState
        title="Website widget and beyond"
        description="Deploy this agent as a website chat bubble first, with an embeddable snippet, allowed domains, and appearance settings. Additional channels follow one at a time."
        phase="Phase 4 (website channel and embeddable customer experience)"
      />
    </main>
  );
}
