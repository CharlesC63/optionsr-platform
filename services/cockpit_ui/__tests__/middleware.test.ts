import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { middleware } from "@/middleware";
import type { NextRequest } from "next/server";

const ORIGINAL = { ...process.env };

function makeReq(authHeader?: string): NextRequest {
  const headers = new Headers();
  if (authHeader) headers.set("authorization", authHeader);
  return {
    headers,
    url: "http://localhost/dashboard",
  } as unknown as NextRequest;
}

describe("middleware (HTTP basic gate)", () => {
  beforeEach(() => {
    delete process.env.COCKPIT_AUTH_USER;
    delete process.env.COCKPIT_AUTH_PASS;
  });
  afterEach(() => {
    process.env.COCKPIT_AUTH_USER = ORIGINAL.COCKPIT_AUTH_USER;
    process.env.COCKPIT_AUTH_PASS = ORIGINAL.COCKPIT_AUTH_PASS;
  });

  it("no-ops when auth env vars are unset", () => {
    const res = middleware(makeReq());
    expect(res.status).toBe(200);
  });

  it("returns 401 when no auth header is present and creds are set", () => {
    process.env.COCKPIT_AUTH_USER = "admin";
    process.env.COCKPIT_AUTH_PASS = "secret";
    const res = middleware(makeReq());
    expect(res.status).toBe(401);
    expect(res.headers.get("WWW-Authenticate")).toContain("Basic");
  });

  it("returns 401 with bad credentials", () => {
    process.env.COCKPIT_AUTH_USER = "admin";
    process.env.COCKPIT_AUTH_PASS = "secret";
    const bad = "Basic " + btoa("admin:wrong");
    const res = middleware(makeReq(bad));
    expect(res.status).toBe(401);
  });

  it("passes through with correct credentials", () => {
    process.env.COCKPIT_AUTH_USER = "admin";
    process.env.COCKPIT_AUTH_PASS = "secret";
    const ok = "Basic " + btoa("admin:secret");
    const res = middleware(makeReq(ok));
    expect(res.status).toBe(200);
  });
});
