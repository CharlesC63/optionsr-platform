import { NextResponse } from "next/server";
import { promises as fs } from "node:fs";
import path from "node:path";
import { getMockReplayDataset } from "@/lib/mock/replay";
import type { ReplayDataset } from "@/lib/replay-types";

export const dynamic = "force-dynamic";

// The backtest engine (libs/optionsr_backtest) writes its replay output here:
//   services/cockpit_ui/mocks/replay_<symbol>_<timeframe>.json
// when invoked with --also-json. The route prefers the on-disk file so that
// regenerating a backtest immediately updates the cockpit /replay page.
//
// If the file is missing or malformed, fall back to the deterministic
// in-memory mock so the page still renders during local development.
const DEFAULT_FIXTURE = "replay_nvda_5m.json";

function fixturePath(symbol: string, timeframe: string): string {
  // Symbol filenames are lowercased to match the writer.
  const fname = `replay_${symbol.toLowerCase()}_${timeframe}.json`;
  return path.join(process.cwd(), "mocks", fname);
}

async function readFixture(filePath: string): Promise<ReplayDataset | null> {
  try {
    const raw = await fs.readFile(filePath, "utf-8");
    const parsed = JSON.parse(raw) as ReplayDataset;
    if (!parsed?.bars?.length) return null;
    return parsed;
  } catch {
    return null;
  }
}

export async function GET(
  request: Request,
): Promise<NextResponse<ReplayDataset>> {
  const url = new URL(request.url);
  const symbol = url.searchParams.get("symbol") ?? "NVDA";
  const timeframe = url.searchParams.get("timeframe") ?? "5m";

  // 1. Try the requested symbol/timeframe fixture
  let dataset = await readFixture(fixturePath(symbol, timeframe));

  // 2. Fall back to the default fixture (NVDA 5m) for any symbol so the page
  //    is never broken — useful during early Phase 1 before multi-symbol
  //    backtests exist.
  if (!dataset) {
    dataset = await readFixture(
      path.join(process.cwd(), "mocks", DEFAULT_FIXTURE),
    );
  }

  // 3. Last resort: in-memory deterministic mock
  if (!dataset) {
    dataset = getMockReplayDataset();
  }

  return NextResponse.json(dataset);
}
