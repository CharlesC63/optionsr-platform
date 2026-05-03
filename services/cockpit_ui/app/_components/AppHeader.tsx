import Link from "next/link";
import { headers } from "next/headers";
import { RunModeBanner } from "@/app/cockpit/_components/RunModeBanner";
import { ParityGateBanner } from "@/app/cockpit/_components/ParityGateBanner";
import { KillSwitchButton } from "@/app/cockpit/_components/KillSwitchButton";
import type { RunMode } from "@/lib/types";

const NAV: ReadonlyArray<{ href: string; label: string }> = [
  { href: "/cockpit", label: "Cockpit" },
  { href: "/dashboard", label: "Dashboard" },
  { href: "/sleeves", label: "Sleeves" },
  { href: "/replay", label: "Replay" },
];

export type AppHeaderActive = "cockpit" | "dashboard" | "sleeves" | "replay";

function readRunMode(): RunMode {
  const raw = (process.env.OPTIONSR_RUN_MODE ?? "backtest").toLowerCase();
  if (raw === "live" || raw === "live_shadow") return raw;
  return "backtest";
}

export function AppHeader({ active }: { active: AppHeaderActive }) {
  // Touch headers() to mark this as dynamic (so RunMode reflects env per-request).
  void headers();
  const mode = readRunMode();

  return (
    <header className="border-b border-border bg-background">
      <div className="flex flex-wrap items-center gap-3 px-4 py-2">
        <Link
          href="/cockpit"
          className="text-base font-semibold tracking-tight text-text"
        >
          OptionsR<span className="text-primary">.</span>
        </Link>
        <nav aria-label="Primary" className="flex gap-1">
          {NAV.map((n) => {
            const isActive = n.href === `/${active}`;
            return (
              <Link
                key={n.href}
                href={n.href}
                aria-current={isActive ? "page" : undefined}
                className={`rounded px-2 py-1 text-sm transition-colors ${
                  isActive
                    ? "bg-surface-alt text-text"
                    : "text-text-muted hover:text-text"
                }`}
              >
                {n.label}
              </Link>
            );
          })}
        </nav>
        <div className="ml-auto flex items-center gap-2">
          <RunModeBanner mode={mode} />
          <KillSwitchButton />
        </div>
      </div>
      <div className="px-4 pb-2">
        <ParityGateBanner />
      </div>
    </header>
  );
}
