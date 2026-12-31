"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { API_URL, HOSTED, REPLAY } from "@/lib/api";
import { REPO_URL } from "@/lib/replay";

const LINKS = [
  { href: "/", label: "Runs", match: (p: string) => p === "/" || p.startsWith("/runs") },
  { href: "/regressions", label: "Regressions", match: (p: string) => p.startsWith("/regressions") },
  { href: "/costs", label: "Costs", match: (p: string) => p.startsWith("/costs") },
  { href: "/stages", label: "One agent at a time", match: (p: string) => p.startsWith("/stages") },
].filter((link) => (REPLAY ? link.href === "/" : !HOSTED));

const TEAM_LINKS = REPLAY
  ? []
  : [
      { href: "/evals", label: "Evaluations", match: (p: string) => p.startsWith("/evals") },
      { href: "/traces", label: "Traces", match: (p: string) => p.startsWith("/traces") },
      { href: "/team", label: "Team", match: (p: string) => p.startsWith("/team") || p.startsWith("/login") },
    ];

export function Nav() {
  const pathname = usePathname();
  return (
    <header className="topbar">
      <div className="topbar-inner">
        <Link href={HOSTED ? "/evals" : "/"} className="brand">
          AgentEval
        </Link>
        <nav className="nav">
          {[...TEAM_LINKS, ...LINKS].map((link) => (
            <Link key={link.href} href={link.href} className={link.match(pathname) ? "active" : ""}>
              {link.label}
            </Link>
          ))}
        </nav>
        <span className="spacer" />
        {REPLAY ? (
          <span className="api-url">
            Recorded replay ·{" "}
            <a href={REPO_URL} target="_blank" rel="noopener">
              GitHub
            </a>
          </span>
        ) : (
          <span className="api-url mono">API {API_URL}</span>
        )}
      </div>
    </header>
  );
}
