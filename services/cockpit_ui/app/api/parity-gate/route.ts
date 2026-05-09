import { NextResponse } from "next/server";
import { promises as fs } from "node:fs";
import path from "node:path";
import type {
  ParityGateStatus,
  ParityIndicatorStatus,
  RunMode,
} from "@/lib/types";

export const dynamic = "force-dynamic";

// Names of the 7 TOS indicators we expect parity for in Phase 2+.
const EXPECTED_INDICATORS: readonly string[] = [
  "ten_x_bars",
  "quant_pivots",
  "squeeze_ultra",
  "hi_lo_pro",
  "ready_aim_fire",
  "reversal_signals",
  "momentum_continuation",
];

interface RawParityFile {
  generated_at?: string;
  indicators?: Array<{
    indicator?: string;
    name?: string;
    passed?: boolean;
    skipped?: boolean;
    parity_rate?: number | null;
    note?: string;
  }>;
}

function placeholder(): ParityGateStatus {
  const indicators: ParityIndicatorStatus[] = EXPECTED_INDICATORS.map(
    (name) => ({
      name,
      passed: false,
      skipped: true,
      parity_rate: null,
      note: "pending: TOS export fixtures not yet provided",
    }),
  );
  return {
    run_mode: (process.env.OPTIONSR_RUN_MODE as RunMode) ?? "backtest",
    allowed: false,
    generated_at: new Date().toISOString(),
    indicators,
  };
}

async function loadParityFile(): Promise<ParityGateStatus | null> {
  // Search up from cwd: services/cockpit_ui -> repo root has .parity_status.json
  const candidates = [
    path.resolve(process.cwd(), "../../.parity_status.json"),
    path.resolve(process.cwd(), "../.parity_status.json"),
    path.resolve(process.cwd(), ".parity_status.json"),
  ];
  for (const p of candidates) {
    try {
      const txt = await fs.readFile(p, "utf-8");
      const raw = JSON.parse(txt) as RawParityFile;
      const indicators: ParityIndicatorStatus[] = (raw.indicators ?? []).map(
        (i) => ({
          name: i.indicator ?? i.name ?? "unknown",
          passed: Boolean(i.passed),
          skipped: Boolean(i.skipped),
          parity_rate: i.parity_rate ?? null,
          note: i.note ?? "",
        }),
      );
      // Pad with expected indicators not present in the file
      const seen = new Set(indicators.map((i) => i.name));
      for (const name of EXPECTED_INDICATORS) {
        if (!seen.has(name)) {
          indicators.push({
            name,
            passed: false,
            skipped: true,
            parity_rate: null,
            note: "not yet evaluated",
          });
        }
      }
      const allowed = indicators.every((i) => i.passed && !i.skipped);
      return {
        run_mode: (process.env.OPTIONSR_RUN_MODE as RunMode) ?? "backtest",
        allowed,
        generated_at: raw.generated_at ?? new Date().toISOString(),
        indicators,
      };
    } catch {
      continue;
    }
  }
  return null;
}

export async function GET(): Promise<NextResponse<ParityGateStatus>> {
  const status = (await loadParityFile()) ?? placeholder();
  return NextResponse.json(status);
}
