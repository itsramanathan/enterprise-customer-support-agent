"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { NavItem } from "./agent-nav";

interface TabNavProps {
  basePath: string;
  tabs: NavItem[];
}

/** Renders a horizontal tab strip (Playground's Overview/Display/Voice/Actions/Preview, Build's sub-nav, etc). */
export function TabNav({ basePath, tabs }: TabNavProps) {
  const pathname = usePathname();

  return (
    <div className="tab-nav" role="tablist">
      {tabs.map((tab) => {
        const href = `${basePath}/${tab.segment}`;
        const active = pathname.startsWith(href);
        return (
          <Link
            key={tab.segment}
            href={href}
            role="tab"
            aria-selected={active}
            className={active ? "tab-nav__tab is-active" : "tab-nav__tab"}
          >
            {tab.label}
          </Link>
        );
      })}
    </div>
  );
}
