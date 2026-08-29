import { apiClient } from "@/lib/api-client";
import { formatBytes } from "@/lib/knowledge-source-display";
import { ErrorState } from "@/components/states/ErrorState";

// §12.7 agent scope (viewer+): finalized-only storage for this agent. There is no
// `quota_bytes` at this scope, so this renders an unscaled magnitude indicator (bytes +
// version count) — no filled track, since any width we picked would be an invented
// percentage against a denominator the backend never sent us. A percentage bar belongs only
// to the workspace-scope Settings › Storage card, which has a real `quota_bytes`.
export async function StorageBar({
  workspaceId,
  agentId,
}: {
  workspaceId: string;
  agentId: string;
}) {
  let finalizedBytes: number;
  let versionCount: number;
  try {
    const summary = await apiClient.agentStorage(workspaceId, agentId);
    finalizedBytes = summary.finalized_bytes;
    versionCount = summary.version_count;
  } catch (error) {
    // A storage-bar failure must not take down the rest of the Data-sources page — this slot
    // contains it inline rather than letting it propagate past the page's own try/catch (which
    // only wraps the initial source list fetch, not this component's own request).
    return <ErrorState error={error} />;
  }

  return (
    <div className="storage-bar">
      <span>
        {versionCount} stored file{versionCount === 1 ? "" : "s"} · {formatBytes(finalizedBytes)} used
      </span>
    </div>
  );
}
