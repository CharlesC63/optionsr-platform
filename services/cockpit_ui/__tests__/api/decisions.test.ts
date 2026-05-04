import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/lib/db/queries", () => ({
  getRecentDecisions: vi.fn(),
}));

import { GET } from "@/app/api/decisions/recent/route";
import { getRecentDecisions } from "@/lib/db/queries";
import type { DecisionRecord } from "@/lib/live-types";

const dec: DecisionRecord = {
  id: "dec_x",
  sleeve_id: "A2",
  symbol: "NVDA",
  decided_at: "2026-05-03T14:00:00Z",
  action: "ENTER_LONG",
  confidence: 0.7,
  ev_haircut: 100,
  reason: "test",
};

describe("GET /api/decisions/recent", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("uses default limit of 50", async () => {
    vi.mocked(getRecentDecisions).mockResolvedValue({
      data: [dec],
      meta: { source: "live" },
    });
    const res = await GET(new Request("http://localhost/api/decisions/recent"));
    expect(getRecentDecisions).toHaveBeenCalledWith(50);
    const body = await res.json();
    expect(body.decisions).toHaveLength(1);
  });

  it("respects ?limit= when valid", async () => {
    vi.mocked(getRecentDecisions).mockResolvedValue({
      data: [dec],
      meta: { source: "live" },
    });
    await GET(
      new Request("http://localhost/api/decisions/recent?limit=10"),
    );
    expect(getRecentDecisions).toHaveBeenCalledWith(10);
  });

  it("falls back to default when ?limit= is garbage", async () => {
    vi.mocked(getRecentDecisions).mockResolvedValue({
      data: [],
      meta: { source: "mock" },
    });
    await GET(
      new Request("http://localhost/api/decisions/recent?limit=banana"),
    );
    expect(getRecentDecisions).toHaveBeenCalledWith(50);
  });
});
