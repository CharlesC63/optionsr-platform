// Typed fetch helpers for the cockpit's live data layer.
//
// The client honours `NEXT_PUBLIC_USE_MOCKS=true` by short-circuiting
// to the in-process mock fixtures. That keeps client components, the
// dev server, and component tests behaving identically when no
// Postgres / Redis is available.
//
// All helpers return the same shape the API routes do — `{ data,
// meta }` where `meta.source` is `"live" | "mock"` so the UI can show
// a banner.

import type {
  DecisionRecord,
  KillSwitchState,
  OrderRecord,
  RegimeContext,
  SleeveState,
} from "@/lib/live-types";
import type { Position } from "@/lib/types";
import type { SourceAnnotation } from "@/lib/db/queries";
import { MOCK_POSITIONS } from "@/lib/mock/positions";
import { MOCK_REGIME } from "@/lib/mock/regime";
import { MOCK_SLEEVES } from "@/lib/mock/sleeves";
import { MOCK_DECISIONS } from "@/lib/mock/decisions";
import { MOCK_OPEN_ORDERS, MOCK_RECENT_ORDERS } from "@/lib/mock/orders";
import { MOCK_KILL_SWITCH } from "@/lib/mock/kill-switch";

export interface Envelope<T> {
  data: T;
  meta: SourceAnnotation;
}

export function isMockMode(): boolean {
  if (typeof process !== "undefined") {
    const v = (process.env.NEXT_PUBLIC_USE_MOCKS ?? "").toLowerCase();
    return v === "1" || v === "true" || v === "yes";
  }
  return false;
}

function baseUrl(): string {
  if (typeof window !== "undefined") return "";
  const explicit = process.env.NEXT_PUBLIC_BASE_URL;
  if (explicit) return explicit.replace(/\/$/, "");
  const port = process.env.PORT ?? "3000";
  return `http://localhost:${port}`;
}

async function fetchEnvelope<TKey extends string, TVal>(
  path: string,
  key: TKey,
  init?: RequestInit,
): Promise<Envelope<TVal>> {
  const url = `${baseUrl()}${path}`;
  const res = await fetch(url, {
    ...init,
    headers: { ...(init?.headers ?? {}), accept: "application/json" },
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(`fetch ${path} failed: ${res.status} ${res.statusText}`);
  }
  const json = (await res.json()) as Record<string, unknown>;
  return {
    data: json[key] as TVal,
    meta: (json.meta as SourceAnnotation) ?? { source: "live" },
  };
}

export async function fetchPositions(): Promise<Envelope<Position[]>> {
  if (isMockMode()) {
    return { data: MOCK_POSITIONS, meta: { source: "mock" } };
  }
  return fetchEnvelope<"positions", Position[]>("/api/positions", "positions");
}

export async function fetchRegime(): Promise<Envelope<RegimeContext>> {
  if (isMockMode()) return { data: MOCK_REGIME, meta: { source: "mock" } };
  return fetchEnvelope<"regime", RegimeContext>(
    "/api/regime/current",
    "regime",
  );
}

export async function fetchSleeves(): Promise<Envelope<SleeveState[]>> {
  if (isMockMode()) return { data: MOCK_SLEEVES, meta: { source: "mock" } };
  return fetchEnvelope<"sleeves", SleeveState[]>("/api/sleeves", "sleeves");
}

export async function fetchRecentDecisions(
  limit = 50,
): Promise<Envelope<DecisionRecord[]>> {
  if (isMockMode()) {
    return {
      data: MOCK_DECISIONS.slice(0, limit),
      meta: { source: "mock" },
    };
  }
  return fetchEnvelope<"decisions", DecisionRecord[]>(
    `/api/decisions/recent?limit=${limit}`,
    "decisions",
  );
}

export async function fetchOpenOrders(): Promise<Envelope<OrderRecord[]>> {
  if (isMockMode()) {
    return { data: MOCK_OPEN_ORDERS, meta: { source: "mock" } };
  }
  return fetchEnvelope<"orders", OrderRecord[]>("/api/orders/open", "orders");
}

export async function fetchRecentOrders(
  limit = 50,
): Promise<Envelope<OrderRecord[]>> {
  if (isMockMode()) {
    return {
      data: MOCK_RECENT_ORDERS.slice(0, limit),
      meta: { source: "mock" },
    };
  }
  return fetchEnvelope<"orders", OrderRecord[]>(
    `/api/orders/recent?limit=${limit}`,
    "orders",
  );
}

export async function fetchKillSwitch(): Promise<Envelope<KillSwitchState>> {
  if (isMockMode()) {
    return { data: MOCK_KILL_SWITCH, meta: { source: "mock" } };
  }
  return fetchEnvelope<"state", KillSwitchState>(
    "/api/kill_switch/state",
    "state",
  );
}
