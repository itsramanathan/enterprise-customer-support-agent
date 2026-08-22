"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { AGENT_NAV } from "./agent-nav";

interface AgentSidebarProps {
  agentId: string;
  agentName: string;
}

export function AgentSidebar({ agentId, agentName }: AgentSidebarProps) {
  const pathname = usePathname();
  const base = `/agents/${agentId}`;

  return (
    <nav className="agent-sidebar" aria-label={`${agentName} sections`}>
      <p className="agent-sidebar__agent-name">{agentName}</p>
      <ul className="agent-sidebar__list">
        {AGENT_NAV.map((group) => {
          const href = `${base}/${group.segment}`;
          const active = pathname.startsWith(href);
          return (
            <li key={group.segment}>
              <Link href={group.children ? `${href}/${group.children[0].segment}` : href} className={active ? "agent-sidebar__link is-active" : "agent-sidebar__link"}>
                {group.label}
              </Link>
              {group.children && active ? (
                <ul className="agent-sidebar__sublist">
                  {group.children.map((child) => {
                    const childHref = `${href}/${child.segment}`;
                    const childActive = pathname.startsWith(childHref);
                    return (
                      <li key={child.segment}>
                        <Link href={childHref} className={childActive ? "agent-sidebar__sublink is-active" : "agent-sidebar__sublink"}>
                          {child.label}
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
