import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/db/postgres", () => ({
  query: vi.fn(),
  PostgresUnavailableError: class PostgresUnavailableError extends Error {
    constructor(msg = "postgres unavailable") {
      super(msg);
      this.name = "PostgresUnavailableError";
    }
  },
}));

vi.mock("@/lib/db/redis", () => ({
  redisGetJSON: vi.fn(),
}));

import { query, PostgresUnavailableError } from "@/lib/db/postgres";
import { redisGetJSON } from "@/lib/db/redis";
import {
  getKillSwitchState,
  getPositions,
  getRecentDecisions,
  getRegimeContext,
  getSleeves,
  shouldUseMocks,
} from "@/lib/db/queries";

describe("queries — mock fallback", () => {
  const ORIGINAL = { ...process.env };
  beforeEach(() => {
    process.env.USE_MOCKS = "false";
    process.env.NEXT_PUBLIC_USE_MOCKS = "false";
    vi.clearAllMocks();
  });
  afterEach(() => {
    process.env.USE_MOCKS = ORIGINAL.USE_MOCKS;
    process.env.NEXT_PUBLIC_USE_MOCKS = ORIGINAL.NEXT_PUBLIC_USE_MOCKS;
  });

  it("shouldUseMocks() honours USE_MOCKS env var", () => {
    process.env.USE_MOCKS = "true";
    expect(shouldUseMocks()).toBe(true);
    process.env.USE_MOCKS = "false";
    expect(shouldUseMocks()).toBe(false);
  });

  it("getPositions returns mock data when postgres unavailable", async () => {
    vi.mocked(query).mockRejectedValue(new PostgresUnavailableError());
    const r = await getPositions();
    expect(r.meta.source).toBe("mock");
    expect(r.meta.reason).toBe("no-driver");
    expect(r.data.length).toBeGreaterThan(0);
  });

  it("getPositions returns mock data with live-error reason on query failure", async () => {
    vi.mocked(query).mockRejectedValue(new Error("connection refused"));
    const r = await getPositions();
    expect(r.meta.source).toBe("mock");
    expect(r.meta.reason).toBe("live-error");
  });

  it("getPositions returns live data on success", async () => {
    vi.mocked(query).mockResolvedValue({
      rows: [
        {
          id: "p_live",
          symbol: "AAPL",
          side: "long",
          structure: "long_call",
          contracts: 1,
          strike: 100,
          strike_2: null,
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
        },
      ],
    } as never);
    const r = await getPositions();
    expect(r.meta.source).toBe("live");
    expect(r.data[0].id).toBe("p_live");
  });

  it("getRegimeContext returns mock when redis misses", async () => {
    vi.mocked(redisGetJSON).mockResolvedValue(null);
    const r = await getRegimeContext();
    expect(r.meta).toEqual({ source: "mock", reason: "redis-miss" });
  });

  it("getRegimeContext returns live when redis hits", async () => {
    vi.mocked(redisGetJSON).mockResolvedValue({
      generated_at: "2026-05-03T00:00:00Z",
      regime: "chop",
      gex_state: "negative_gex",
    });
    const r = await getRegimeContext();
    expect(r.meta.source).toBe("live");
    expect(r.data.regime).toBe("chop");
  });

  it("getKillSwitchState returns mock on miss", async () => {
    vi.mocked(redisGetJSON).mockResolvedValue(null);
    const r = await getKillSwitchState();
    expect(r.meta.source).toBe("mock");
  });

  it("getRecentDecisions clamps the limit", async () => {
    vi.mocked(query).mockRejectedValue(new PostgresUnavailableError());
    const r = await getRecentDecisions(99999);
    expect(r.meta.source).toBe("mock");
    // mock array length is 5; the slice should never throw
    expect(r.data.length).toBeLessThanOrEqual(5);
  });

  it("getSleeves uses mock fallback", async () => {
    vi.mocked(query).mockRejectedValue(new PostgresUnavailableError());
    const r = await getSleeves();
    expect(r.meta.source).toBe("mock");
    expect(r.data.length).toBeGreaterThan(0);
  });
});
