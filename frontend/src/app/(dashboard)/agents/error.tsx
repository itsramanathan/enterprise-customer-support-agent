"use client";

import { ErrorState } from "@/components/states/ErrorState";

export default function AgentsError({ error, reset }: { error: Error; reset: () => void }) {
  return (
    <main className="dashboard-main">
      <ErrorState error={error} onRetry={reset} />
    </main>
  );
}
