import { NextResponse } from "next/server";
import { getMockReplayDataset } from "@/lib/mock/replay";
import type { ReplayDataset } from "@/lib/replay-types";

export const dynamic = "force-dynamic";

// Phase 1: always returns the mock fixture.
// Phase 2: read parquet from experiments/sleeve_a/replays/*.parquet via a
// Python sidecar (the optionsr_core service) and return the same shape.
export async function GET(): Promise<NextResponse<ReplayDataset>> {
  return NextResponse.json(getMockReplayDataset());
}
