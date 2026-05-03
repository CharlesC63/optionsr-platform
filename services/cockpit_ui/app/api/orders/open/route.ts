import { NextResponse } from "next/server";
import type { OrderRecord } from "@/lib/live-types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { getOpenOrders } from "@/lib/db/queries";

export const dynamic = "force-dynamic";

export interface OrdersResponse {
  orders: OrderRecord[];
  meta: SourceAnnotation;
}

export async function GET(): Promise<NextResponse<OrdersResponse>> {
  const { data, meta } = await getOpenOrders();
  return NextResponse.json({ orders: data, meta });
}
