import { NextResponse } from "next/server";
import { MOCK_RECOMMENDATIONS } from "@/lib/mock/recommendations";
import type { TradeRecommendation } from "@/lib/types";

export const dynamic = "force-dynamic";

export async function GET(): Promise<NextResponse<TradeRecommendation[]>> {
  return NextResponse.json(MOCK_RECOMMENDATIONS);
}
