import { NextResponse } from "next/server";
import type { DraftTrade, EVCheckResponse, EVGateResult } from "@/lib/types";

export const dynamic = "force-dynamic";

// Mock EV-gate evaluator — Phase 1 deterministic stand-in.
// Phase 2 will swap this for a call into libs/optionsr_core/ev_engine.
function evaluate(draft: DraftTrade): EVCheckResponse {
  const debit = Math.max(draft.mid_price, 0.01);
  const notional = debit * draft.contracts * 100;

  // Simulated EV: scaled by mid price + a small structure bonus
  const structureBonus =
    draft.structure === "vertical_call" || draft.structure === "vertical_put"
      ? 1.1
      : draft.structure === "iron_condor"
        ? 1.05
        : 1.0;
  const evRaw = notional * 0.18 * structureBonus;
  const haircut = notional * 0.08; // slippage + fees + adverse selection
  const evHaircut = evRaw - haircut;

  const gates: EVGateResult[] = [
    {
      gate_name: "EV Haircut Positive",
      passed: evHaircut > 0,
      value: Math.round(evHaircut * 100) / 100,
      threshold: 0,
      unit: "$",
      message:
        evHaircut > 0
          ? "Post-cost expected value is positive."
          : "Trade does not survive its own slippage + fees.",
    },
    {
      gate_name: "Per-Name Notional Cap",
      passed: notional <= 300,
      value: Math.round(notional * 100) / 100,
      threshold: 300,
      unit: "$",
      message:
        notional <= 300
          ? "Within $300 per-name notional cap."
          : `Exceeds $300 per-name cap by $${(notional - 300).toFixed(2)}.`,
    },
    {
      gate_name: "Min Contracts",
      passed: draft.contracts >= 1,
      value: draft.contracts,
      threshold: 1,
      unit: "ct",
      message:
        draft.contracts >= 1
          ? "Contract count valid."
          : "At least one contract required.",
    },
    {
      gate_name: "Symbol Whitelisted",
      passed: /^[A-Z]{1,5}$/.test(draft.symbol),
      value: draft.symbol.length,
      threshold: 1,
      unit: "ch",
      message:
        /^[A-Z]{1,5}$/.test(draft.symbol)
          ? `${draft.symbol} accepted.`
          : "Symbol must be 1-5 uppercase letters.",
    },
    {
      gate_name: "Expiry In Range",
      passed: isExpiryInRange(draft.expiry),
      value: dteOf(draft.expiry),
      threshold: 7,
      unit: "d",
      message: isExpiryInRange(draft.expiry)
        ? "Expiry between 7 and 90 days out."
        : "Expiry must be 7-90 days out.",
    },
    {
      gate_name: "Mid Price Sane",
      passed: draft.mid_price > 0.05 && draft.mid_price < 50,
      value: draft.mid_price,
      threshold: 0.05,
      unit: "$",
      message:
        draft.mid_price > 0.05 && draft.mid_price < 50
          ? "Mid price within plausible range."
          : "Mid price implausible — refresh quote.",
    },
  ];

  return {
    draft,
    gates,
    all_pass: gates.every((g) => g.passed),
    ev_haircut: Math.round(evHaircut * 100) / 100,
  };
}

function dteOf(iso: string): number {
  const ms = new Date(iso).getTime() - Date.now();
  return Math.round(ms / 86_400_000);
}

function isExpiryInRange(iso: string): boolean {
  const dte = dteOf(iso);
  return dte >= 7 && dte <= 90;
}

export async function POST(req: Request): Promise<NextResponse> {
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "invalid JSON" }, { status: 400 });
  }
  const draft = body as DraftTrade;
  if (
    typeof draft?.symbol !== "string" ||
    typeof draft?.contracts !== "number" ||
    typeof draft?.strike !== "number" ||
    typeof draft?.expiry !== "string" ||
    typeof draft?.mid_price !== "number"
  ) {
    return NextResponse.json(
      { error: "invalid draft trade payload" },
      { status: 400 },
    );
  }
  return NextResponse.json(evaluate(draft));
}
