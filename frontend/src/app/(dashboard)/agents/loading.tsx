import { LoadingState } from "@/components/states/LoadingState";

export default function AgentsLoading() {
  return (
    <main className="dashboard-main">
      <LoadingState label="Loading agents…" />
    </main>
  );
}
