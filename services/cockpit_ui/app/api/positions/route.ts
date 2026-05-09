import { NextResponse } from "next/server";
import { MOCK_POSITIONS } from "@/lib/mock/positions";
import type { Position } from "@/lib/types";

export const dynamic = "force-dynamic";

export async function GET(): Promise<NextResponse<Position[]>> {
  return NextResponse.json(MOCK_POSITIONS);
}
