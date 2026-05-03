import { NextResponse } from "next/server";
import type { SleeveState } from "@/lib/live-types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { getSleeves } from "@/lib/db/queries";

export const dynamic = "force-dynamic";

export interface SleevesResponse {
  sleeves: SleeveState[];
  meta: SourceAnnotation;
}

export async function GET(): Promise<NextResponse<SleevesResponse>> {
  const { data, meta } = await getSleeves();
  return NextResponse.json({ sleeves: data, meta });
}
