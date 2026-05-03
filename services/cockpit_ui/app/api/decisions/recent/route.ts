import { NextResponse } from "next/server";
import type { DecisionRecord } from "@/lib/live-types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { getRecentDecisions } from "@/lib/db/queries";

export const dynamic = "force-dynamic";

const DEFAULT_LIMIT = 50;

export interface DecisionsResponse {
  decisions: DecisionRecord[];
  meta: SourceAnnotation;
}

export async function GET(
  request: Request,
): Promise<NextResponse<DecisionsResponse>> {
  const url = new URL(request.url);
  const raw = url.searchParams.get("limit");
  const parsed = raw ? Number(raw) : DEFAULT_LIMIT;
  const limit =
    Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : DEFAULT_LIMIT;
  const { data, meta } = await getRecentDecisions(limit);
  return NextResponse.json({ decisions: data, meta });
}
