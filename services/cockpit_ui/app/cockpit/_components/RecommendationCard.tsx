"use client";

import { useState } from "react";
import type { TradeRecommendation } from "@/lib/types";
import {
  contractLabel,
  fmtUSD,
  structureLabel,
  timeUntil,
} from "@/lib/format";
import { ConfidenceBar } from "./ConfidenceBar";
import { SleeveBadge } from "./SleeveBadge";

export function RecommendationCard({ rec }: { rec: TradeRecommendation }) {
  const [decision, setDecision] = useState<"pending" | "executed" | "skipped">(
    "pending",
  );
  const evPositive = rec.ev_haircut > 0;
  const passesGate = rec.confidence >= 0.65;

  const action =
    rec.action === "BUY_TO_OPEN" ? "BUY" : "SELL";
  const headline = `${action} ${rec.contracts} ${contractLabel({
    symbol: rec.symbol,
    structure: rec.structure,
    strike: rec.strike,
    strike_2: rec.strike_2,
    expiry: rec.expiry,
  })} @ $${rec.mid_price.toFixed(2)} mid`;

  const ensembleAgreement =
    rec.lookback_votes.filter((v) => v.vote !== 0).length;

  return (
    <article
      className={`rounded-md border bg-surface p-4 transition-colors ${
        passesGate ? "border-border" : "border-border/60 opacity-80"
      } ${decision !== "pending" ? "opacity-60" : ""}`}
      aria-label={`Recommendation ${rec.symbol} ${structureLabel(rec.structure)}`}
    >
      <header className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-2">
          <SleeveBadge sleeve={rec.sleeve} />
          <span className="text-xs text-text-muted">
            {structureLabel(rec.structure)}
          </span>
        </div>
        <div
          className="text-xs text-text-muted tabular-nums"
          aria-label={`Decision time remaining: ${timeUntil(rec.expires_at)}`}
        >
          decides in <span className="text-text">{timeUntil(rec.expires_at)}</span>
        </div>
      </header>

      <div className="mono mt-3 text-base font-medium text-text">
        {headline}
      </div>

      <div className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
        <div>
          <ConfidenceBar value={rec.confidence} />
        </div>
        <div className="flex flex-col items-end justify-between">
          <div className="text-xs text-text-muted">EV (haircut)</div>
          <div
            className={`mono text-base font-medium ${evPositive ? "text-success" : "text-error"}`}
            aria-label={`Expected value after haircut: ${fmtUSD(rec.ev_haircut)}`}
          >
            {fmtUSD(rec.ev_haircut, { sign: true })}
            <span className="ml-1 text-xs text-text-faint">
              raw {fmtUSD(rec.ev_raw)}
            </span>
          </div>
        </div>
      </div>

      <div className="mt-3 flex items-center gap-2 text-xs text-text-muted">
        <span className="text-text-muted">Ensemble:</span>
        <div className="flex gap-1" aria-label="Lookback ensemble votes">
          {rec.lookback_votes.map((v) => {
            const sym = v.vote === 1 ? "▲" : v.vote === -1 ? "▼" : "■";
            const cls =
              v.vote === 1
                ? "text-success"
                : v.vote === -1
                  ? "text-error"
                  : "text-text-faint";
            return (
              <span
                key={v.window}
                className={`mono ${cls}`}
                title={`${v.window} ${sym} p=${v.probability.toFixed(2)}`}
                aria-label={`${v.window} ${sym} probability ${v.probability.toFixed(2)}`}
              >
                {sym}
                <span className="text-text-faint">{v.window}</span>
              </span>
            );
          })}
        </div>
        <span className="ml-auto">
          {ensembleAgreement}/{rec.lookback_votes.length} agree
        </span>
      </div>

      <div className="mt-2 flex flex-wrap gap-1.5" aria-label="Indicator confluence">
        {rec.indicator_confluence.map((i) => (
          <span
            key={i.name}
            className="inline-flex items-center gap-1 rounded border border-border bg-surface-alt px-1.5 py-0.5 text-xs text-text-muted"
            title={`${i.name}: ${i.state} (weight ${i.weight.toFixed(2)})`}
          >
            <span
              aria-hidden
              className={
                i.state === "bullish"
                  ? "text-success"
                  : i.state === "bearish"
                    ? "text-error"
                    : "text-text-faint"
              }
            >
              {i.state === "bullish" ? "▲" : i.state === "bearish" ? "▼" : "■"}
            </span>
            <span className="text-text">{i.name}</span>
          </span>
        ))}
      </div>

      <p className="mt-3 text-sm leading-relaxed text-text-muted">
        <span className="font-medium text-text">Why:</span> {rec.why_this_trade}
      </p>

      {!passesGate && (
        <div className="mt-3 rounded border border-warning/40 bg-warning/10 px-2 py-1.5 text-xs text-warning">
          Below 0.65 confidence threshold — informational only, will not auto-route.
        </div>
      )}

      <div className="mt-4 flex gap-2">
        <button
          type="button"
          onClick={() => setDecision("executed")}
          disabled={decision !== "pending" || !passesGate}
          className="flex-1 rounded border border-success/50 bg-success/10 px-3 py-2 text-sm font-medium text-success transition-colors hover:bg-success/20 disabled:cursor-not-allowed disabled:opacity-50"
          aria-label={`Execute ${rec.symbol} recommendation`}
        >
          {decision === "executed" ? "Executed ✓" : "EXECUTE"}
        </button>
        <button
          type="button"
          onClick={() => setDecision("skipped")}
          disabled={decision !== "pending"}
          className="flex-1 rounded border border-border bg-surface-alt px-3 py-2 text-sm font-medium text-text-muted transition-colors hover:bg-border disabled:cursor-not-allowed disabled:opacity-50"
          aria-label={`Skip ${rec.symbol} recommendation`}
        >
          {decision === "skipped" ? "Skipped" : "SKIP"}
        </button>
      </div>
    </article>
  );
}
