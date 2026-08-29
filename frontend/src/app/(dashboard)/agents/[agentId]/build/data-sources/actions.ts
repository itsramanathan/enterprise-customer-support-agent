"use server";

import { revalidatePath } from "next/cache";
import { apiClient, CreateSourceInput, UpdateSourceInput } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import {
  AgentStorageSummary,
  IngestionJob,
  KnowledgeSource,
  RetrievalChunk,
  SourceVersionPreview,
  WorkspaceStorageSummary,
} from "@/lib/types";

// Every mutation revalidates the Data sources page so the list/status badges reflect the
// backend's fresh derived state (docs/specs/phase2-contracts.md §6: status is derived, never
// stored — this client never computes it, it always re-reads it).
const PATH = (agentId: string) => `/agents/${agentId}/build/data-sources`;

export async function createSourceAction(
  agentId: string,
  input: CreateSourceInput,
): Promise<KnowledgeSource> {
  const workspace = await getCurrentWorkspace();
  const { source } = await apiClient.createSource(workspace.id, agentId, input);
  revalidatePath(PATH(agentId));
  return source;
}

export async function updateSourceAction(
  agentId: string,
  sourceId: string,
  input: UpdateSourceInput,
): Promise<KnowledgeSource> {
  const workspace = await getCurrentWorkspace();
  const { source } = await apiClient.updateSource(workspace.id, agentId, sourceId, input);
  revalidatePath(PATH(agentId));
  return source;
}

export async function disableSourceAction(agentId: string, sourceId: string): Promise<KnowledgeSource> {
  const workspace = await getCurrentWorkspace();
  const { source } = await apiClient.disableSource(workspace.id, agentId, sourceId);
  revalidatePath(PATH(agentId));
  return source;
}

// §2: the inline runner executes synchronously inside this request, so the job returned here
// is very often already terminal — the caller still polls jobStatusAction to terminal (below)
// because the CONTRACT is 202+poll, not because this slice's runner needs it.
export async function trainSourceAction(agentId: string, sourceId: string): Promise<IngestionJob> {
  const workspace = await getCurrentWorkspace();
  const { job } = await apiClient.trainSource(workspace.id, agentId, sourceId);
  revalidatePath(PATH(agentId));
  return job;
}

export async function jobStatusAction(agentId: string, jobId: string): Promise<IngestionJob> {
  const workspace = await getCurrentWorkspace();
  const { job } = await apiClient.getJob(workspace.id, agentId, jobId);
  return job;
}

// A derived view that depends on an async job's outcome must be refreshed when the job reaches
// a terminal state, not when the job is created (worker mode: `POST .../train` returns 202
// while the job is still queued, so the `revalidatePath` inside trainSourceAction above refetches
// too early to see the flip). The card calls this once, when its own poll loop or initial train
// response observes a terminal status (`isJobTerminal`/`shouldRefreshOnJobUpdate` in
// knowledge-source-display.ts) — after that, revalidating the whole page (rather than
// re-fetching just this one source) keeps the card's badge/active-version AND the
// board/retrieval-preview's view of the source list consistent with each other, both re-derived
// from the same page.tsx `listSources` call.
export async function refreshSourceAction(agentId: string): Promise<void> {
  revalidatePath(PATH(agentId));
}

// Side-effect free (§4) — no revalidatePath, this never writes anything.
export async function retrievalPreviewAction(
  agentId: string,
  query: string,
  limit?: number,
): Promise<RetrievalChunk[]> {
  const workspace = await getCurrentWorkspace();
  const { chunks } = await apiClient.retrievalPreview(workspace.id, agentId, query, limit);
  return chunks;
}

// --- File product journey (§17) ---

// Side-effect free (§17.1) — no revalidatePath, this never writes anything. Copies the
// retrievalPreviewAction pattern above verbatim: a read of an already-persisted version's
// text has nothing for the board's list/status badges to re-derive.
export async function sourceVersionPreviewAction(
  agentId: string,
  sourceId: string,
  which: "latest" | "active",
): Promise<SourceVersionPreview> {
  const workspace = await getCurrentWorkspace();
  return apiClient.sourceVersionPreview(workspace.id, agentId, sourceId, which);
}

// §12.3 POST: creates a new file source (version 1). Mutates, so — like createSourceAction —
// it revalidates the page so the list/status badges reflect the backend's fresh derived state.
export async function uploadSourceAction(agentId: string, formData: FormData): Promise<KnowledgeSource> {
  const workspace = await getCurrentWorkspace();
  const { source } = await apiClient.uploadSource(workspace.id, agentId, formData);
  revalidatePath(PATH(agentId));
  return source;
}

// §12.3 PUT: appends version N+1 to an existing file source (§1's "edit = new version").
export async function uploadSourceVersionAction(
  agentId: string,
  sourceId: string,
  formData: FormData,
): Promise<KnowledgeSource> {
  const workspace = await getCurrentWorkspace();
  const { source } = await apiClient.uploadSourceVersion(workspace.id, agentId, sourceId, formData);
  revalidatePath(PATH(agentId));
  return source;
}

// §12.7 agent scope — read-only, side-effect free, no revalidatePath.
export async function agentStorageAction(agentId: string): Promise<AgentStorageSummary> {
  const workspace = await getCurrentWorkspace();
  return apiClient.agentStorage(workspace.id, agentId);
}

// §12.7 workspace scope (admin+ — enforced server-side by require_membership; a viewer/editor
// calling this simply gets the backend's 403) — read-only, side-effect free, no
// revalidatePath.
export async function workspaceStorageAction(): Promise<WorkspaceStorageSummary> {
  const workspace = await getCurrentWorkspace();
  return apiClient.workspaceStorage(workspace.id);
}
