import { apiClient } from "./api-client";
import { WorkspaceMembership } from "./types";

// Phase 1 (docs/specs/phase1-contracts.md §3/§6): the backend owns identity and tenancy.
// There is no more DEMO_WORKSPACE_ID env fallback — a workspace id is a claim the backend
// checks against membership, never a fact the frontend hands it. The caller's workspace is
// resolved fresh, per request, from GET /api/v1/auth/me.
//
// This phase does not ship a workspace switcher (not in scope) — every caller operates on
// the first membership returned. Revisit if/when multi-workspace UI is requested.
export class NoWorkspaceMembershipError extends Error {
  constructor() {
    super("This account is not a member of any workspace.");
    this.name = "NoWorkspaceMembershipError";
  }
}

export async function getCurrentWorkspace(): Promise<WorkspaceMembership> {
  const { workspaces } = await apiClient.getMe();
  const [workspace] = workspaces;
  if (!workspace) {
    throw new NoWorkspaceMembershipError();
  }
  return workspace;
}
