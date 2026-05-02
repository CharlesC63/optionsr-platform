import { describe, it, expect, vi, beforeEach } from "vitest";
import { api, ApiError } from "../src/lib/api";

describe("api()", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.unstubAllGlobals();
  });

  it("attaches bearer token when present", async () => {
    localStorage.setItem("cockpit.access_token", "tok");
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ x: 1 }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const out = await api<{ x: number }>("/api/anything");
    expect(out.x).toBe(1);
    const headers = fetchMock.mock.calls[0][1].headers as Headers;
    expect(headers.get("Authorization")).toBe("Bearer tok");
  });

  it("throws ApiError with detail from body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        statusText: "Unauthorized",
        json: () => Promise.resolve({ detail: "missing bearer token" }),
      }),
    );
    await expect(api("/api/x")).rejects.toBeInstanceOf(ApiError);
    try {
      await api("/api/x");
    } catch (e) {
      expect((e as ApiError).status).toBe(401);
      expect((e as ApiError).message).toBe("missing bearer token");
    }
  });

  it("falls back to statusText when body has no detail", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 503,
        statusText: "Service Unavailable",
        json: () => Promise.reject(new Error("not json")),
      }),
    );
    try {
      await api("/api/x");
    } catch (e) {
      expect((e as ApiError).message).toBe("Service Unavailable");
    }
  });
});
