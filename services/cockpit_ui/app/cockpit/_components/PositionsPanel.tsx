import type { Position } from "@/lib/types";
import { fmtUSD } from "@/lib/format";
import { PositionRow } from "./PositionRow";

export function PositionsPanel({ positions }: { positions: Position[] }) {
  const totalUnrealized = positions.reduce(
    (s, p) => s + p.unrealized_pnl,
    0,
  );
  const totalRealized = positions.reduce((s, p) => s + p.realized_pnl, 0);
  const totalDelta = positions.reduce((s, p) => s + p.delta, 0);
  const totalTheta = positions.reduce((s, p) => s + p.theta, 0);

  return (
    <section
      className="flex h-full flex-col"
      aria-label="Active positions"
    >
      <div className="flex items-baseline justify-between">
        <h2 className="text-lg font-semibold text-text">Active Positions</h2>
        <span className="text-xs text-text-muted">
          {positions.length} open
        </span>
      </div>

      <div className="mt-3 grid grid-cols-2 gap-2 rounded border border-border bg-surface p-3 text-xs">
        <Stat
          label="Unrealized"
          value={fmtUSD(totalUnrealized, { sign: true })}
          tone={totalUnrealized >= 0 ? "good" : "bad"}
        />
        <Stat
          label="Realized"
          value={fmtUSD(totalRealized, { sign: true })}
          tone={totalRealized >= 0 ? "good" : "bad"}
        />
        <Stat label="Net Δ" value={totalDelta.toFixed(0)} />
        <Stat label="Net Θ/day" value={totalTheta.toFixed(0)} />
      </div>

      <div className="mt-3 flex-1 space-y-2 overflow-y-auto pr-1">
        {positions.map((p) => (
          <PositionRow key={p.id} position={p} />
        ))}
      </div>
    </section>
  );
}

function Stat({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: "good" | "bad";
}) {
  const cls =
    tone === "good"
      ? "text-success"
      : tone === "bad"
        ? "text-error"
        : "text-text";
  return (
    <div>
      <div className="text-text-faint">{label}</div>
      <div className={`mono text-sm font-medium ${cls}`}>{value}</div>
    </div>
  );
}
