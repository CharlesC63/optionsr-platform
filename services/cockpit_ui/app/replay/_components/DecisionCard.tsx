import type { ReplayBar } from "@/lib/replay-types";
import { INDICATOR_KEYS, INDICATOR_LABELS } from "@/lib/replay-types";
import { fmtUSD } from "@/lib/format";

const ACTION_LABEL: Record<string, string> = {
  ENTER_LONG: "ENTER LONG",
  ENTER_SHORT: "ENTER SHORT",
  EXIT: "EXIT",
  SKIP_NO_SIGNAL: "SKIP — no signal",
  SKIP_BLOCKED: "SKIP — blocked",
  NO_OP: "NO-OP",
};

const ACTION_GLYPH: Record<string, string> = {
  ENTER_LONG: "▲",
  ENTER_SHORT: "▼",
  EXIT: "✕",
  SKIP_NO_SIGNAL: "◆",
  SKIP_BLOCKED: "◆",
  NO_OP: "◇",
};

const ACTION_COLOR: Record<string, string> = {
  ENTER_LONG: "text-success border-success/40 bg-success/10",
  ENTER_SHORT: "text-error border-error/40 bg-error/10",
  EXIT: "text-warning border-warning/40 bg-warning/10",
  SKIP_NO_SIGNAL: "text-text-muted border-border bg-surface-alt",
  SKIP_BLOCKED: "text-warning border-warning/40 bg-warning/10",
  NO_OP: "text-text-faint border-border bg-surface-alt",
};

export function DecisionCard({ bar }: { bar: ReplayBar | null }) {
  if (!bar) {
    return (
      <div className="rounded border border-dashed border-border p-4 text-sm text-text-muted">
        Select a bar (or press play) to see the bot&apos;s decision.
      </div>
    );
  }

  const ts = new Date(bar.ts * 1000).toISOString().replace("T", " ").slice(0, 19);

  return (
    <div className="space-y-3" aria-label={`Bot decision at ${ts}`}>
      <div>
        <div className="text-xs text-text-muted">Selected Bar</div>
        <div className="mono text-sm text-text">
          {ts} · {bar.symbol}
        </div>
      </div>

      <div
        className={`rounded border px-3 py-2 ${ACTION_COLOR[bar.decision_action]}`}
      >
        <div className="flex items-baseline justify-between">
          <span className="text-xs uppercase tracking-wide opacity-80">
            Decision
          </span>
          <span className="mono text-xs">
            conf {(bar.confluence_score * 100).toFixed(0)}%
          </span>
        </div>
        <div className="mono mt-1 text-base font-semibold">
          <span aria-hidden>{ACTION_GLYPH[bar.decision_action]}</span>{" "}
          {ACTION_LABEL[bar.decision_action]}
        </div>
        {bar.decision_payload.strike !== undefined && (
          <div className="mono mt-0.5 text-xs">
            {bar.decision_payload.contracts}× ${bar.decision_payload.strike}{" "}
            {bar.decision_payload.side === "long" ? "Call" : "Put"} ·{" "}
            {bar.decision_payload.expiry}
          </div>
        )}
      </div>

      <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
        <Row label="Regime" value={bar.regime} />
        <Row
          label="Sleeves"
          value={bar.sleeves_qualified.length === 0 ? "—" : bar.sleeves_qualified.join(", ")}
        />
        <Row label="O" value={bar.open.toFixed(2)} mono />
        <Row label="H" value={bar.high.toFixed(2)} mono />
        <Row label="L" value={bar.low.toFixed(2)} mono />
        <Row label="C" value={bar.close.toFixed(2)} mono />
        <Row label="Vol" value={bar.volume.toLocaleString()} mono />
      </div>

      <section aria-label="Indicator state">
        <div className="text-xs font-medium text-text">Indicators</div>
        <table className="mt-1 w-full text-xs">
          <thead className="text-text-faint">
            <tr>
              <th className="text-left">Name</th>
              <th className="text-right">Value</th>
              <th className="text-right">Signal</th>
              <th className="text-right">Wt</th>
            </tr>
          </thead>
          <tbody>
            {INDICATOR_KEYS.map((k) => {
              const s = bar.indicators[k];
              const tone =
                s.signal === "fire"
                  ? "text-success"
                  : s.signal === "hold"
                    ? "text-warning"
                    : "text-text-faint";
              const glyph =
                s.signal === "fire" ? "▲" : s.signal === "hold" ? "■" : "·";
              return (
                <tr key={k} className="border-t border-border/50">
                  <td className="py-0.5 text-text">{INDICATOR_LABELS[k]}</td>
                  <td className="mono py-0.5 text-right text-text-muted">
                    {typeof s.value === "number" ? s.value.toFixed(2) : s.value}
                  </td>
                  <td className={`mono py-0.5 text-right ${tone}`}>
                    <span aria-hidden>{glyph}</span> {s.signal}
                  </td>
                  <td className="mono py-0.5 text-right text-text-faint">
                    {s.weight.toFixed(2)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      <section aria-label="EV calculation" className="rounded border border-border bg-surface-alt p-2">
        <div className="text-xs font-medium text-text">EV calc</div>
        <div className="mt-1 grid grid-cols-2 gap-y-1 text-xs">
          <Row label="EV" value={fmtUSD(bar.ev, { sign: true })} mono />
          <Row label="Win-rate prior" value={bar.win_rate_prior.toFixed(3)} mono />
          <Row label="Payoff ratio" value={bar.payoff_ratio.toFixed(2)} mono />
          <Row label="Kelly" value={bar.kelly_fraction.toFixed(3)} mono />
          <Row label="Sizing" value={fmtUSD(bar.sizing_dollars)} mono />
        </div>
      </section>

      <section aria-label="Risk gates">
        <div className="text-xs font-medium text-text">Risk gates</div>
        <ul className="mt-1 space-y-0.5 text-xs">
          {bar.gates_passed.map((g) => (
            <li key={`p-${g}`} className="flex gap-2 text-success">
              <span aria-hidden>✓</span>
              <span className="text-text">{g}</span>
            </li>
          ))}
          {bar.gates_failed.map((g) => (
            <li key={`f-${g}`} className="flex gap-2 text-error">
              <span aria-hidden>✕</span>
              <span className="text-text">{g}</span>
            </li>
          ))}
          {bar.gates_passed.length === 0 && bar.gates_failed.length === 0 && (
            <li className="text-text-faint">— no gates evaluated —</li>
          )}
        </ul>
      </section>

      <section aria-label="Why">
        <div className="text-xs font-medium text-text">Why</div>
        <p className="mt-0.5 text-xs leading-relaxed text-text-muted">
          {bar.reason}
        </p>
      </section>

      <ShapOverlay barId={`${bar.symbol}-${bar.ts}`} />
    </div>
  );
}

// Hook for the Sleeve B4 SHAP overlay. Owned by the B4 quant — when
// their feature-attribution payload is wired into the replay dataset,
// this component reads `bar.shap` (or fetches per-bar) and renders
// the contribution bars. Render-only stub today so the slot exists
// and the contract is visible. Toggle with NEXT_PUBLIC_SHAP_OVERLAY=true.
function ShapOverlay({ barId }: { barId: string }) {
  if (process.env.NEXT_PUBLIC_SHAP_OVERLAY !== "true") return null;
  return (
    <section
      aria-label="SHAP feature attribution (B4)"
      className="rounded border border-dashed border-border bg-surface-alt p-2 text-xs text-text-muted"
      data-testid="shap-overlay-stub"
      data-bar-id={barId}
    >
      <div className="font-medium text-text">SHAP overlay</div>
      <p className="mt-0.5">
        Stub — Sleeve B4 will populate per-bar feature attributions.
      </p>
    </section>
  );
}

function Row({
  label,
  value,
  mono,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div className="flex justify-between gap-2">
      <span className="text-text-muted">{label}</span>
      <span className={`${mono ? "mono" : ""} text-text`}>{value}</span>
    </div>
  );
}
