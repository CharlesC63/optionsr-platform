import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/lib/db/queries", () => ({
  getOpenOrders: vi.fn(),
  getRecentOrders: vi.fn(),
}));

import { GET as getOpen } from "@/app/api/orders/open/route";
import { GET as getRecent } from "@/app/api/orders/recent/route";
import { getOpenOrders, getRecentOrders } from "@/lib/db/queries";
import type { OrderRecord } from "@/lib/live-types";

const order: OrderRecord = {
  id: "ord1",
  symbol: "NVDA",
  side: "BUY",
  status: "WORKING",
  contracts: 1,
  limit_price: 1,
  filled_price: null,
  submitted_at: "2026-05-03T14:00:00Z",
  updated_at: "2026-05-03T14:00:00Z",
  sleeve_id: "A2",
};

describe("GET /api/orders/open", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("returns open orders", async () => {
    vi.mocked(getOpenOrders).mockResolvedValue({
      data: [order],
      meta: { source: "live" },
    });
    const res = await getOpen();
    const body = await res.json();
    expect(body.orders).toHaveLength(1);
    expect(body.orders[0].status).toBe("WORKING");
  });
});

describe("GET /api/orders/recent", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("respects ?limit=", async () => {
    vi.mocked(getRecentOrders).mockResolvedValue({
      data: [order],
      meta: { source: "live" },
    });
    await getRecent(new Request("http://localhost/api/orders/recent?limit=5"));
    expect(getRecentOrders).toHaveBeenCalledWith(5);
  });
});
