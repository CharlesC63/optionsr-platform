import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/lib/db/queries", () => ({
  getSleeves: vi.fn(),
}));

import { GET } from "@/app/api/sleeves/route";
import { getSleeves } from "@/lib/db/queries";

describe("GET /api/sleeves", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("returns sleeve list with meta", async () => {
    vi.mocked(getSleeves).mockResolvedValue({
      data: [
        {
          sleeve_id: "A2",
          label: "Bear Scanner",
          status: "armed",
          profit_factor: 1.5,
          t_stat: 2.1,
          decay: 0.1,
          last_evaluated_at: "2026-05-02T22:10:00Z",
        },
      ],
      meta: { source: "live" },
    });
    const res = await GET();
    const body = await res.json();
    expect(body.sleeves).toHaveLength(1);
    expect(body.sleeves[0].sleeve_id).toBe("A2");
    expect(body.meta.source).toBe("live");
  });
});
