"use server";

import { revalidatePath } from "next/cache";
import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";
import { BulkAction, BulkResultRow } from "@/lib/types";

// New file (not actions.ts — TASK-0016.4 is single owner of that one, see the subtask
// overview §3 contention note 3) so this subtask and .4 never open the same file.
//
// Every bulk action (train/disable/enable) goes through the ONE `sources:bulk` route
// (docs/specs/phase2-contracts.md §16.5), even a one-id selection — there is no separate
// single-source path here. The single-source `POST .../sources/{sid}/enable` route (§16.4)
// exists but is never called from this board: BulkActionBar always operates on an explicit id
// list, so bulk is the one code path regardless of how many rows were selected.
const PATH = (agentId: string) => `/agents/${agentId}/build/data-sources`;

export async function runBulkSourceAction(
  agentId: string,
  ids: string[],
  action: BulkAction,
  reason?: string,
): Promise<BulkResultRow[]> {
  const workspace = await getCurrentWorkspace();
  const { results } = await apiClient.bulkSourceAction(workspace.id, agentId, ids, action, reason);
  // Every mutation revalidates the Data sources page (actions.ts's own rule, mirrored here) so
  // the list/status badges reflect the backend's fresh derived state rather than an optimistic
  // guess — a bulk train's queued rows and a bulk enable's cleared active_version both need this.
  revalidatePath(PATH(agentId));
  return results;
}
