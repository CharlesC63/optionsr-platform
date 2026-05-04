import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchKillSwitch,
  fetchOpenOrders,
  fetchPositions,
  fetchRecentDecisions,
  fetchRecentOrders,
  fetchRegime,
  fetchSleeves,
  isMockMode,
} from "@/lib/api/client";

const ORIGINAL = { ...process.env };

describe("api/client — mock mode short-circuit", () => {
  beforeEach(() => {
    process.env.NEXT_PUBLIC_USE_MOCKS = "true";
  });
  afterEach(() => {
    process.env.NEXT_PUBLIC_USE_MOCKS = ORIGINAL.NEXT_PUBLIC_USE_MOCKS;
  });

  it("isMockMode reflects env", () => {
    expect(isMockMode()).toBe(true);
    process.env.NEXT_PUBLIC_USE_MOCKS = "false";
    expect(isMockMode()).toBe(false);
  });

  it("fetchPositions returns mocks without hitting the network", async () => {
    const spy = vi.spyOn(globalThis, "fetch");
    const r = await fetchPositions();
    expect(r.meta.source).toBe("mock");
    expect(r.data.length).toBeGreaterThan(0);
    expect(spy).not.toHaveBeenCalled();
  });

  it("each helper short-circuits in mock mode", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValue(new Error("should not be called"));
    await fetchRegime();
    await fetchSleeves();
    await fetchRecentDecisions();
    await fetchOpenOrders();
    await fetchRecentOrders();
    await fetchKillSwitch();
    expect(spy).not.toHaveBeenCalled();
  });
});

describe("api/client — live mode", () => {
  beforeEach(() => {
    process.env.NEXT_PUBLIC_USE_MOCKS = "false";
  });
  afterEach(() => {
    process.env.NEXT_PUBLIC_USE_MOCKS = ORIGINAL.NEXT_PUBLIC_USE_MOCKS;
    vi.restoreAllMocks();
  });

  it("fetchPositions parses the envelope", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({ positions: [{ id: "p1" }], meta: { source: "live" } }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    const r = await fetchPositions();
    expect(r.meta.source).toBe("live");
    expect(r.data).toEqual([{ id: "p1" }]);
  });

  it("throws when fetch returns non-OK", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("nope", { status: 500, statusText: "Server Error" }),
    );
    await expect(fetchPositions()).rejects.toThrow(/500/);
  });
});
