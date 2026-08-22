"use server";

import { revalidatePath } from "next/cache";
import { apiClient } from "@/lib/api-client";
import { getCurrentWorkspace } from "@/lib/workspace";

// Server Actions instead of a client-fetched API route: these already run in the same
// Node server process as api-client (cookies() resolves correctly), so there is nothing to
// proxy — unlike login/logout, which must run before any session cookie exists (see
// src/app/api/session/route.ts).

export async function createAgentAction(formData: FormData): Promise<void> {
  const name = String(formData.get("name") ?? "").trim();
  if (!name) return;
  const workspace = await getCurrentWorkspace();
  await apiClient.createAgent(workspace.id, name);
  revalidatePath("/agents");
}

export async function renameAgentAction(agentId: string, name: string): Promise<void> {
  const trimmed = name.trim();
  if (!trimmed) return;
  const workspace = await getCurrentWorkspace();
  await apiClient.renameAgent(workspace.id, agentId, trimmed);
  revalidatePath("/agents");
}

export async function duplicateAgentAction(agentId: string): Promise<void> {
  const workspace = await getCurrentWorkspace();
  await apiClient.duplicateAgent(workspace.id, agentId);
  revalidatePath("/agents");
}

export async function archiveAgentAction(agentId: string): Promise<void> {
  const workspace = await getCurrentWorkspace();
  await apiClient.archiveAgent(workspace.id, agentId);
  revalidatePath("/agents");
}
