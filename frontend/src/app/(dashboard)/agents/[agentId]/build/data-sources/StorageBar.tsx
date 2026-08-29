import { apiClient } from "@/lib/api-client";
import { formatBytes } from "@/lib/knowledge-source-display";

// §12.7 agent scope (viewer+): finalized-only storage for this agent. There is no
// `quota_bytes` at this scope, so the bar is a magnitude indicator, not a percentage — do not
// invent a denominator here (that belongs to the workspace-scope Settings › Storage card).
export async function StorageBar({
  workspaceId,
  agentId,
}: {
  workspaceId: string;
  agentId: string;
}) {
  const { finalized_bytes, version_count } = await apiClient.agentStorage(workspaceId, agentId);

  return (
    <div className="storage-bar">
      <span>
        {version_count} stored file{version_count === 1 ? "" : "s"} · {formatBytes(finalized_bytes)}{" "}
        used
      </span>
      <div className="storage-bar__track">
        <div className="storage-bar__fill" style={{ width: finalized_bytes > 0 ? "100%" : "0%" }} />
      </div>
    </div>
  );
}
