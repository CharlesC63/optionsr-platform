import { NextResponse } from "next/server";
import type { KillSwitchState } from "@/lib/live-types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { getKillSwitchState } from "@/lib/db/queries";

export const dynamic = "force-dynamic";

export interface KillSwitchResponse {
  state: KillSwitchState;
  meta: SourceAnnotation;
}

export async function GET(): Promise<NextResponse<KillSwitchResponse>> {
  const { data, meta } = await getKillSwitchState();
  return NextResponse.json({ state: data, meta });
}
