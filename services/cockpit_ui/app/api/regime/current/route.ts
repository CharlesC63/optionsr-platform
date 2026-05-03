import { NextResponse } from "next/server";
import type { RegimeContext } from "@/lib/live-types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { getRegimeContext } from "@/lib/db/queries";

export const dynamic = "force-dynamic";

export interface RegimeResponse {
  regime: RegimeContext;
  meta: SourceAnnotation;
}

export async function GET(): Promise<NextResponse<RegimeResponse>> {
  const { data, meta } = await getRegimeContext();
  return NextResponse.json({ regime: data, meta });
}
