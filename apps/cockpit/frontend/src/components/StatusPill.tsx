import type { SleeveStatus } from "@/lib/types";

const map: Record<SleeveStatus, string> = {
  ACTIVE: "bg-accent/20 text-accent border-accent/40",
  PAPER: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  HOLD: "bg-slate-700/40 text-slate-400 border-slate-600",
};

export function StatusPill({ status }: { status: SleeveStatus }) {
  return (
    <span
      data-testid="status-pill"
      className={`inline-block px-2 py-0.5 text-xs rounded border ${map[status]}`}
    >
      {status}
    </span>
  );
}
