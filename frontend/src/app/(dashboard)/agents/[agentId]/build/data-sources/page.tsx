import { ComingNextState } from "@/components/states/ComingNextState";

export default function BuildDataSourcesPage() {
  return (
    <ComingNextState
      title="Data sources"
      description="Upload files, paste text, crawl a website, or add Q&A pairs, then watch ingestion, chunking, embedding, and retrain status here."
      phase="Phase 2 (knowledge sources and training pipeline)"
    />
  );
}
