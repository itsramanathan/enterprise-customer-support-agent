import { redirect } from "next/navigation";
import { apiClient } from "@/lib/api-client";
import { WorkspaceHeader } from "@/components/nav/WorkspaceHeader";

export default async function DashboardLayout({ children }: { children: React.ReactNode }) {
  // Middleware already gates on cookie presence; this is the real, backend-verified check
  // (docs/specs/phase1-contracts.md §0) — it also keeps the layout correct if it is ever
  // rendered outside the middleware's matcher (e.g. server actions).
  const me = await apiClient.getMe().catch(() => null);
  if (!me) {
    redirect("/login");
  }

  const workspaceName = me.workspaces[0]?.name ?? me.user.email;

  return (
    <>
      <WorkspaceHeader workspaceName={workspaceName} />
      <div className="dashboard-shell">{children}</div>
    </>
  );
}
