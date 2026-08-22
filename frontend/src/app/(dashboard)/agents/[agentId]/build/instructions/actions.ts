"use server";

import { revalidatePath } from "next/cache";
import { apiClient, DraftConfigInput } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { AgentConfigVersion } from "@/lib/types";

// Writes go to the DRAFT row only (docs/specs/phase1-contracts.md §4) — production reads
// agents.active_version_id, so this action provably cannot change served behavior. The path
// revalidated below re-renders the whole Instructions page, but the "Active published: vN"
// banner is sourced from a separately-fetched active config (see page.tsx), so this action
// has no way to move that number even indirectly.
export async function saveDraftAction(
  agentId: string,
  input: DraftConfigInput,
): Promise<AgentConfigVersion> {
  const workspace = await getCurrentWorkspace();
  const { config } = await apiClient.putDraftConfig(workspace.id, agentId, input);
  revalidatePath(`/agents/${agentId}/build/instructions`);
  return config;
}

// Publish: draft -> published, agents.active_version_id repointed, in one backend
// transaction (§4). The next edit after this forks a new draft server-side.
export async function publishDraftAction(agentId: string): Promise<AgentConfigVersion> {
  const workspace = await getCurrentWorkspace();
  const { config } = await apiClient.publishConfig(workspace.id, agentId);
  revalidatePath(`/agents/${agentId}/build/instructions`);
  return config;
}
