import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { ErrorState } from "@/components/states/ErrorState";
import { KnowledgeSource } from "@/lib/types";
import { SourcesBoard } from "./SourcesBoard";
import { UploadSlot } from "./UploadSlot";
import { StorageSlot } from "./StorageSlot";
import { VersionDownloadLink } from "./UploadControl";

// §5: viewer can list/read/preview; create/edit/disable/train require editor+.
function canMutate(role: string): boolean {
  return role === "editor" || role === "admin" || role === "owner";
}

export default async function BuildDataSourcesPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;

  let sources: KnowledgeSource[];
  let workspaceId: string;
  let mutable: boolean;
  try {
    const workspace = await getCurrentWorkspace();
    const { sources: loaded } = await apiClient.listSources(workspace.id, agentId);
    sources = loaded;
    workspaceId = workspace.id;
    mutable = canMutate(workspace.role);
  } catch (error) {
    return <ErrorState error={error} />;
  }

  return (
    <div className="data-sources">
      <SourcesBoard
        agentId={agentId}
        workspaceId={workspaceId}
        initialSources={sources}
        canMutate={mutable}
        uploadSlot={<UploadSlot agentId={agentId} workspaceId={workspaceId} canMutate={mutable} />}
        storageSlot={<StorageSlot agentId={agentId} workspaceId={workspaceId} canMutate={mutable} />}
        fileActionsSlot={(ctx) => (
          <VersionDownloadLink ctx={ctx} workspaceId={workspaceId} agentId={agentId} canMutate={mutable} />
        )}
      />
    </div>
  );
}
