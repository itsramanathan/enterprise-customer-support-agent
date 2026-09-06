import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { ErrorState } from "@/components/states/ErrorState";
import { parseSourceListFilters } from "@/lib/knowledge-source-filters";
import { KnowledgeSource } from "@/lib/types";
import { DataSourcesBoardClient } from "./DataSourcesBoardClient";
import { UploadSlot } from "./UploadSlot";
import { StorageSlot } from "./StorageSlot";

// §5: viewer can list/read/preview; create/edit/disable/train require editor+.
function canMutate(role: string): boolean {
  return role === "editor" || role === "admin" || role === "owner";
}

export default async function BuildDataSourcesPage({
  params,
  searchParams,
}: {
  params: Promise<{ agentId: string }>;
  // TASK-0016 §16.3: ?q=&source_type=&status= — the server applies this filter
  // (apiClient.listSources's filters argument), never the browser.
  searchParams: Promise<{ q?: string; source_type?: string; status?: string }>;
}) {
  const { agentId } = await params;
  const rawSearchParams = await searchParams;
  const filters = parseSourceListFilters(rawSearchParams);

  let sources: KnowledgeSource[];
  let workspaceId: string;
  let mutable: boolean;
  try {
    const workspace = await getCurrentWorkspace();
    const { sources: loaded } = await apiClient.listSources(workspace.id, agentId, undefined, filters);
    sources = loaded;
    workspaceId = workspace.id;
    mutable = canMutate(workspace.role);
  } catch (error) {
    return <ErrorState error={error} />;
  }

  return (
    <div className="data-sources">
      <DataSourcesBoardClient
        agentId={agentId}
        workspaceId={workspaceId}
        mutable={mutable}
        initialSources={sources}
        initialFilters={filters}
        uploadSlot={<UploadSlot agentId={agentId} workspaceId={workspaceId} canMutate={mutable} />}
        storageSlot={<StorageSlot agentId={agentId} workspaceId={workspaceId} canMutate={mutable} />}
      />
    </div>
  );
}
