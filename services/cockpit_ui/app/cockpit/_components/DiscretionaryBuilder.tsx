"use client";

import { useEffect, useState } from "react";
import type {
  DraftTrade,
  EVCheckResponse,
  OptionStructure,
  TradeAction,
} from "@/lib/types";
import { fmtUSD } from "@/lib/format";
import { EVGatesIndicator } from "./EVGatesIndicator";

const STRUCTURES: ReadonlyArray<{ id: OptionStructure; label: string }> = [
  { id: "long_call", label: "Long Call" },
  { id: "long_put", label: "Long Put" },
  { id: "vertical_call", label: "Bull Call Vertical" },
  { id: "vertical_put", label: "Bear Put Vertical" },
  { id: "iron_condor", label: "Iron Condor" },
];

function defaultExpiry(): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + 21);
  return d.toISOString().slice(0, 10);
}

export function DiscretionaryBuilder() {
  const [draft, setDraft] = useState<DraftTrade>({
    symbol: "NVDA",
    structure: "long_call",
    action: "BUY_TO_OPEN",
    contracts: 1,
    strike: 980,
    expiry: defaultExpiry(),
    mid_price: 2.5,
  });
  const [check, setCheck] = useState<EVCheckResponse | null>(null);
  const [submitState, setSubmitState] = useState<"idle" | "submitted">(
    "idle",
  );

  // Live EV computation — debounced to ~250ms
  useEffect(() => {
    const handle = setTimeout(() => {
      void (async () => {
        try {
          const res = await fetch("/api/ev-gates/check", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(draft),
          });
          if (res.ok) {
            const data = (await res.json()) as EVCheckResponse;
            setCheck(data);
          }
        } catch {
          /* ignore — mock layer */
        }
      })();
    }, 250);
    return () => clearTimeout(handle);
  }, [draft]);

  const allPass = check?.all_pass ?? false;
  const isVertical =
    draft.structure === "vertical_call" ||
    draft.structure === "vertical_put" ||
    draft.structure === "iron_condor";

  function update<K extends keyof DraftTrade>(key: K, val: DraftTrade[K]) {
    setDraft((d) => ({ ...d, [key]: val }));
  }

  return (
    <section
      className="flex h-full flex-col"
      aria-label="Discretionary trade construction"
    >
      <div className="flex items-baseline justify-between">
        <h2 className="text-lg font-semibold text-text">
          Discretionary Construction
        </h2>
        <span className="text-xs text-text-muted">sole manual path</span>
      </div>
      <p className="mt-1 text-xs text-text-muted">
        Submit unlocks only when all 6 EV gates pass.
      </p>

      <form
        className="mt-3 flex-1 space-y-3 overflow-y-auto pr-1"
        onSubmit={(e) => {
          e.preventDefault();
          if (allPass) setSubmitState("submitted");
        }}
      >
        <Field label="Symbol">
          <input
            type="text"
            value={draft.symbol}
            onChange={(e) =>
              update("symbol", e.target.value.toUpperCase().slice(0, 5))
            }
            className="mono w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary"
            aria-label="Symbol"
            maxLength={5}
          />
        </Field>

        <Field label="Structure">
          <select
            value={draft.structure}
            onChange={(e) =>
              update("structure", e.target.value as OptionStructure)
            }
            className="w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary"
            aria-label="Structure"
          >
            {STRUCTURES.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
        </Field>

        <Field label="Action">
          <select
            value={draft.action}
            onChange={(e) => update("action", e.target.value as TradeAction)}
            className="w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary"
            aria-label="Action"
          >
            <option value="BUY_TO_OPEN">Buy to Open</option>
            <option value="SELL_TO_OPEN">Sell to Open</option>
          </select>
        </Field>

        <div className="grid grid-cols-2 gap-2">
          <Field label="Contracts">
            <input
              type="number"
              min={1}
              value={draft.contracts}
              onChange={(e) =>
                update("contracts", Math.max(1, Number(e.target.value) || 1))
              }
              className="mono w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary"
            />
          </Field>
          <Field label="Mid Price">
            <input
              type="number"
              step="0.05"
              min={0.05}
              value={draft.mid_price}
              onChange={(e) =>
                update("mid_price", Number(e.target.value) || 0)
              }
              className="mono w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary"
            />
          </Field>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <Field label="Strike">
            <input
              type="number"
              step="0.5"
              value={draft.strike}
              onChange={(e) => update("strike", Number(e.target.value) || 0)}
              className="mono w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary"
            />
          </Field>
          <Field label={isVertical ? "Strike 2" : "Strike 2 (n/a)"}>
            <input
              type="number"
              step="0.5"
              disabled={!isVertical}
              value={draft.strike_2 ?? ""}
              onChange={(e) =>
                update("strike_2", Number(e.target.value) || undefined)
              }
              className="mono w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary disabled:opacity-40"
            />
          </Field>
        </div>

        <Field label="Expiry">
          <input
            type="date"
            value={draft.expiry}
            onChange={(e) => update("expiry", e.target.value)}
            className="mono w-full rounded border border-border bg-surface px-2 py-1.5 text-text focus:border-primary"
          />
        </Field>

        {check && (
          <>
            <div className="rounded border border-border bg-surface p-3">
              <div className="flex items-baseline justify-between">
                <span className="text-sm text-text-muted">EV (haircut)</span>
                <span
                  className={`mono text-base font-medium ${
                    check.ev_haircut > 0 ? "text-success" : "text-error"
                  }`}
                >
                  {fmtUSD(check.ev_haircut, { sign: true })}
                </span>
              </div>
            </div>
            <EVGatesIndicator gates={check.gates} />
          </>
        )}

        <button
          type="submit"
          disabled={!allPass || submitState === "submitted"}
          className={`w-full rounded px-3 py-2 text-sm font-semibold transition-colors ${
            allPass && submitState !== "submitted"
              ? "border border-success bg-success text-background hover:bg-success/90"
              : "cursor-not-allowed border border-border bg-surface-alt text-text-faint"
          }`}
          aria-label={
            allPass
              ? "Submit trade — all gates pass"
              : "Submit disabled — gates failing"
          }
        >
          {submitState === "submitted"
            ? "Submitted ✓"
            : allPass
              ? "SUBMIT (all gates pass)"
              : "SUBMIT (gates failing)"}
        </button>
      </form>
    </section>
  );
}

function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <label className="block">
      <span className="block text-xs text-text-muted">{label}</span>
      <span className="mt-1 block">{children}</span>
    </label>
  );
}
