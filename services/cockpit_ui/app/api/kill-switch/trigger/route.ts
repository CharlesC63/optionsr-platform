import { NextResponse } from "next/server";
import type { KillSwitchRequest, KillSwitchResponse } from "@/lib/types";

export const dynamic = "force-dynamic";

export async function POST(req: Request): Promise<NextResponse> {
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "invalid JSON" }, { status: 400 });
  }
  const payload = body as KillSwitchRequest;
  if (payload?.confirm !== true || typeof payload?.reason !== "string") {
    return NextResponse.json(
      {
        error:
          "kill-switch requires {confirm: true, reason: string}; refusing to fire",
      },
      { status: 400 },
    );
  }
  // Phase 1: mock — does not touch any real systems.
  const resp: KillSwitchResponse = {
    ok: true,
    triggered_at: new Date().toISOString(),
    reason: payload.reason,
  };
  return NextResponse.json(resp);
}
