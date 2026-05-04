import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

// HTTP-Basic single-admin gate.
//
// Activated only when `COCKPIT_AUTH_USER` AND `COCKPIT_AUTH_PASS` are
// both set. Otherwise the middleware no-ops (mock-mode dev workflow).
// `_next/*`, `favicon.ico`, and image assets are bypassed via the
// matcher below.
//
// Edge runtime can't import `node:crypto`; the Web Crypto API works
// for constant-time-ish comparison on short ascii credentials, and
// Buffer is provided by Next.js's edge polyfill for `atob`-style use.

const BASIC_PREFIX = "Basic ";

function decodeBasic(header: string): { user: string; pass: string } | null {
  if (!header.startsWith(BASIC_PREFIX)) return null;
  const b64 = header.slice(BASIC_PREFIX.length).trim();
  let raw: string;
  try {
    // atob is available in the edge runtime.
    raw = atob(b64);
  } catch {
    return null;
  }
  const idx = raw.indexOf(":");
  if (idx < 0) return null;
  return { user: raw.slice(0, idx), pass: raw.slice(idx + 1) };
}

function safeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let mismatch = 0;
  for (let i = 0; i < a.length; i++) {
    mismatch |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return mismatch === 0;
}

export function middleware(req: NextRequest): NextResponse {
  const expectedUser = process.env.COCKPIT_AUTH_USER;
  const expectedPass = process.env.COCKPIT_AUTH_PASS;
  if (!expectedUser || !expectedPass) return NextResponse.next();

  const header = req.headers.get("authorization") ?? "";
  const creds = decodeBasic(header);
  if (
    creds &&
    safeEqual(creds.user, expectedUser) &&
    safeEqual(creds.pass, expectedPass)
  ) {
    return NextResponse.next();
  }

  return new NextResponse("Authentication required", {
    status: 401,
    headers: { "WWW-Authenticate": 'Basic realm="OptionsR Cockpit"' },
  });
}

export const config = {
  // Apply to everything except Next.js internals + static assets.
  matcher: ["/((?!_next/|favicon.ico|.*\\.(?:png|jpg|jpeg|svg|ico|webp)).*)"],
};
