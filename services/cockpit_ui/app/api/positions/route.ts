import { NextResponse } from "next/server";
import type { Position } from "@/lib/types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { getPositions } from "@/lib/db/queries";

export const dynamic = "force-dynamic";

export interface PositionsResponse {
  positions: Position[];
  meta: SourceAnnotation;
}

export async function GET(): Promise<NextResponse<PositionsResponse>> {
  const { data, meta } = await getPositions();
  return NextResponse.json({ positions: data, meta });
}
