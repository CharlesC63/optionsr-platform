import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/lib/db/queries", () => ({
  getKillSwitchState: vi.fn(),
}));

import { GET } from "@/app/api/kill_switch/state/route";
import { getKillSwitchState } from "@/lib/db/queries";

describe("GET /api/kill_switch/state", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("returns the kill-switch payload", async () => {
    vi.mocked(getKillSwitchState).mockResolvedValue({
      data: {
        active: true,
        changed_at: "2026-05-03T15:00:00Z",
        reason: "operator halt",
        source: "operator",
      },
      meta: { source: "live" },
    });
    const res = await GET();
    const body = await res.json();
    expect(body.state.active).toBe(true);
    expect(body.state.source).toBe("operator");
    expect(body.meta.source).toBe("live");
  });
});
