import { NextResponse } from "next/server";
import type { RunMode } from "@/lib/types";

export const dynamic = "force-dynamic";

const VALID: readonly RunMode[] = ["backtest", "live_shadow", "live"] as const;

function readRunMode(): RunMode {
  const raw = (process.env.OPTIONSR_RUN_MODE ?? "backtest").toLowerCase();
  return (VALID as readonly string[]).includes(raw)
    ? (raw as RunMode)
    : "backtest";
}

export async function GET(): Promise<NextResponse<{ run_mode: RunMode }>> {
  return NextResponse.json({ run_mode: readRunMode() });
}
