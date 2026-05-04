import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/lib/db/queries", () => ({
  getRegimeContext: vi.fn(),
}));

import { GET } from "@/app/api/regime/current/route";
import { getRegimeContext } from "@/lib/db/queries";

describe("GET /api/regime/current", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("returns the live regime payload", async () => {
    vi.mocked(getRegimeContext).mockResolvedValue({
      data: {
        generated_at: "2026-05-03T15:30:00Z",
        regime: "trend_up",
        gex_state: "positive_gex",
        confidence: 0.7,
      },
      meta: { source: "live" },
    });
    const res = await GET();
    const body = await res.json();
    expect(body.regime.regime).toBe("trend_up");
    expect(body.meta.source).toBe("live");
  });

  it("falls through to mock with reason when redis misses", async () => {
    vi.mocked(getRegimeContext).mockResolvedValue({
      data: {
        generated_at: "2026-05-03T15:30:00Z",
        regime: "unknown",
        gex_state: "neutral",
      },
      meta: { source: "mock", reason: "redis-miss" },
    });
    const res = await GET();
    const body = await res.json();
    expect(body.meta).toEqual({ source: "mock", reason: "redis-miss" });
  });
});
