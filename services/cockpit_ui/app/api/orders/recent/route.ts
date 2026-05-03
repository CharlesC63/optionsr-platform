import { NextResponse } from "next/server";
import type { OrderRecord } from "@/lib/live-types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { getRecentOrders } from "@/lib/db/queries";

export const dynamic = "force-dynamic";

const DEFAULT_LIMIT = 50;

export interface OrdersResponse {
  orders: OrderRecord[];
  meta: SourceAnnotation;
}

export async function GET(
  request: Request,
): Promise<NextResponse<OrdersResponse>> {
  const url = new URL(request.url);
  const raw = url.searchParams.get("limit");
  const parsed = raw ? Number(raw) : DEFAULT_LIMIT;
  const limit =
    Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : DEFAULT_LIMIT;
  const { data, meta } = await getRecentOrders(limit);
  return NextResponse.json({ orders: data, meta });
}
