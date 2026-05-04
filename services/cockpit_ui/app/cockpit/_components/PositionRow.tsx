import type { Position } from "@/lib/types";
import {
  contractLabel,
  fmtPct,
  fmtPrice,
  fmtUSD,
  structureLabel,
} from "@/lib/format";

function pnlColor(n: number): string {
  if (n > 0) return "text-success";
  if (n < 0) return "text-error";
  return "text-text-muted";
}

function stopProximityColor(distPct: number): string {
  // distance_to_stop is signed: more negative = closer to stop
  const abs = Math.abs(distPct);
  if (abs < 3) return "text-error";
  if (abs < 6) return "text-warning";
  return "text-text-muted";
}

export function PositionRow({ position: p }: { position: Position }) {
  const totalPnl = p.unrealized_pnl + p.realized_pnl;
  const unrealizedPct =
    p.entry_price > 0
      ? ((p.current_price - p.entry_price) / p.entry_price) * 100
      : 0;

  return (
    <div
      className="rounded border border-border bg-surface p-3"
      aria-label={`Position ${p.symbol} ${structureLabel(p.structure)}`}
    >
      <div className="flex items-baseline justify-between gap-2">
        <div className="mono text-sm font-medium text-text">
          {contractLabel({
            symbol: p.symbol,
            structure: p.structure,
            strike: p.strike,
            strike_2: p.strike_2,
            expiry: p.expiry,
          })}
        </div>
        <div
          className={`mono text-sm font-medium ${pnlColor(totalPnl)}`}
          aria-label={`Total P&L ${fmtUSD(totalPnl)}`}
        >
          {fmtUSD(totalPnl, { sign: true })}
        </div>
      </div>

      <div className="mt-1 flex items-center justify-between text-xs text-text-muted">
        <span className="tabular-nums">
          {p.contracts} ct · entry ${fmtPrice(p.entry_price)} · mark $
          {fmtPrice(p.current_price)}
        </span>
        <span className={`mono ${pnlColor(p.unrealized_pnl)}`}>
          {fmtPct(unrealizedPct)} unrealized
        </span>
      </div>

      <div className="mt-3 grid grid-cols-4 gap-2 text-xs">
        <Greek label="Δ" value={p.delta} />
        <Greek label="Γ" value={p.gamma} />
        <Greek label="Θ" value={p.theta} />
        <Greek label="V" value={p.vega} />
      </div>

      <div className="mt-3 grid grid-cols-3 gap-2 text-xs">
        <div>
          <div className="text-text-faint">DTE</div>
          <div className="mono text-text">{p.dte}d</div>
        </div>
        <div>
          <div className="text-text-faint">to stop</div>
          <div className={`mono ${stopProximityColor(p.distance_to_stop)}`}>
            {fmtPct(p.distance_to_stop)}
          </div>
        </div>
        <div>
          <div className="text-text-faint">to target</div>
          <div className="mono text-text">
            {fmtPct(p.distance_to_target)}
          </div>
        </div>
      </div>

      {/* P&L bar — shows position between stop and target */}
      <PnlBar
        distanceToStop={p.distance_to_stop}
        distanceToTarget={p.distance_to_target}
      />
    </div>
  );
}

function Greek({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <div className="text-text-faint">{label}</div>
      <div className="mono text-text">{value.toFixed(1)}</div>
    </div>
  );
}

function PnlBar({
  distanceToStop,
  distanceToTarget,
}: {
  distanceToStop: number;
  distanceToTarget: number;
}) {
  const stopAbs = Math.abs(distanceToStop);
  const total = stopAbs + Math.abs(distanceToTarget);
  // Position of "now" within [stop ... target]
  const nowFromStop = total > 0 ? (stopAbs / total) * 100 : 50;
  return (
    <div className="mt-3" aria-hidden>
      <div className="relative h-1.5 overflow-hidden rounded-full bg-surface-alt">
        <div
          className="absolute left-0 top-0 h-full bg-error/40"
          style={{ width: `${nowFromStop}%` }}
        />
        <div
          className="absolute right-0 top-0 h-full bg-success/40"
          style={{ width: `${100 - nowFromStop}%` }}
        />
        <div
          className="absolute top-1/2 h-3 w-px -translate-y-1/2 bg-text"
          style={{ left: `${nowFromStop}%` }}
        />
      </div>
      <div className="mt-0.5 flex justify-between text-[10px] text-text-faint">
        <span>stop</span>
        <span>now</span>
        <span>target</span>
      </div>
    </div>
  );
}
