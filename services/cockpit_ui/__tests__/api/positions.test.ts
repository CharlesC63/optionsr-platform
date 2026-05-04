import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/lib/db/queries", () => ({
  getPositions: vi.fn(),
}));

import { GET } from "@/app/api/positions/route";
import { getPositions } from "@/lib/db/queries";
import type { Position } from "@/lib/types";

const samplePosition: Position = {
  id: "p1",
  symbol: "NVDA",
  side: "long",
  structure: "long_call",
  contracts: 1,
  strike: 100,
  expiry: "2026-06-20",
  entry_price: 1,
  current_price: 2,
  unrealized_pnl: 100,
  realized_pnl: 0,
  delta: 60,
  gamma: 4,
  theta: -2,
  vega: 5,
  dte: 30,
  distance_to_stop: -5,
  distance_to_target: 5,
};

describe("GET /api/positions", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("returns positions and live meta from the live source", async () => {
    vi.mocked(getPositions).mockResolvedValue({
      data: [samplePosition],
      meta: { source: "live" },
    });
    const res = await GET();
    const body = await res.json();
    expect(body.positions).toHaveLength(1);
    expect(body.positions[0].symbol).toBe("NVDA");
    expect(body.meta.source).toBe("live");
  });

  it("propagates mock meta when the live source falls back", async () => {
    vi.mocked(getPositions).mockResolvedValue({
      data: [],
      meta: { source: "mock", reason: "no-driver" },
    });
    const res = await GET();
    const body = await res.json();
    expect(body.positions).toEqual([]);
    expect(body.meta).toEqual({ source: "mock", reason: "no-driver" });
  });
});
