import Link from "next/link";
import { SignOutButton } from "./SignOutButton";

interface WorkspaceHeaderProps {
  workspaceName: string;
}

export function WorkspaceHeader({ workspaceName }: WorkspaceHeaderProps) {
  return (
    <header className="workspace-header">
      <Link href="/agents" className="workspace-header__brand">
        Enterprise Customer Support Agent
      </Link>
      <div className="workspace-header__meta">
        <span className="workspace-header__workspace">{workspaceName}</span>
        <SignOutButton />
      </div>
    </header>
  );
}
