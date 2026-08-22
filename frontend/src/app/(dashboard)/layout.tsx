import { redirect } from "next/navigation";
import { readSession } from "@/lib/auth/session";
import { WorkspaceHeader } from "@/components/nav/WorkspaceHeader";

export default async function DashboardLayout({ children }: { children: React.ReactNode }) {
  const session = await readSession();
  // Middleware already gates unauthenticated requests; this second check keeps the layout
  // correct if it is ever rendered outside the middleware's matcher (e.g. server actions).
  if (!session) {
    redirect("/login");
  }

  return (
    <>
      <WorkspaceHeader workspaceName={session.workspaceName} />
      <div className="dashboard-shell">{children}</div>
    </>
  );
}
