// Server-side data accessors. Each function tries the live source
// (Postgres or Redis) and falls back to the deterministic mock when:
//   - the driver isn't installed
//   - the live source is unreachable
//   - USE_MOCKS=true is set (server-side mirror of NEXT_PUBLIC_USE_MOCKS)

import { query, PostgresUnavailableError } from "./postgres";
import { redisGetJSON } from "./redis";
import type {
  DecisionRecord,
  KillSwitchState,
  OrderRecord,
  RegimeContext,
  SleeveState,
} from "@/lib/live-types";
import type { Position } from "@/lib/types";
import { MOCK_POSITIONS } from "@/lib/mock/positions";
import { MOCK_REGIME } from "@/lib/mock/regime";
import { MOCK_SLEEVES } from "@/lib/mock/sleeves";
import { MOCK_DECISIONS } from "@/lib/mock/decisions";
import { MOCK_OPEN_ORDERS, MOCK_RECENT_ORDERS } from "@/lib/mock/orders";
import { MOCK_KILL_SWITCH } from "@/lib/mock/kill-switch";

export const REDIS_KEY_REGIME = "regime:context:current";
export const REDIS_KEY_KILL_SWITCH = "kill_switch:state";

export function shouldUseMocks(): boolean {
  const v = (
    process.env.USE_MOCKS ??
    process.env.NEXT_PUBLIC_USE_MOCKS ??
    "true"
  ).toLowerCase();
  return v === "1" || v === "true" || v === "yes";
}

export interface SourceAnnotation {
  source: "live" | "mock";
  reason?: string;
}

async function fallback<T>(
  err: unknown,
  mockValue: T,
  label: string,
): Promise<{ data: T; meta: SourceAnnotation }> {
  if (err instanceof PostgresUnavailableError) {
    return { data: mockValue, meta: { source: "mock", reason: "no-driver" } };
  }
  console.warn(`[queries] ${label} live failed:`, (err as Error)?.message);
  return {
    data: mockValue,
    meta: { source: "mock", reason: "live-error" },
  };
}

// ─── Positions ──────────────────────────────────────────────────────

interface PositionRow {
  id: string;
  symbol: string;
  side: string;
  structure: string;
  contracts: number;
  strike: string | number;
  strike_2: string | number | null;
  expiry: string;
  entry_price: string | number;
  current_price: string | number;
  unrealized_pnl: string | number;
  realized_pnl: string | number;
  delta: string | number;
  gamma: string | number;
  theta: string | number;
  vega: string | number;
  dte: number;
  distance_to_stop: string | number;
  distance_to_target: string | number;
}

const num = (v: unknown): number => (v == null ? 0 : Number(v));
const numOrUndef = (v: unknown): number | undefined =>
  v == null ? undefined : Number(v);

function rowToPosition(r: PositionRow): Position {
  return {
    id: r.id,
    symbol: r.symbol,
    side: r.side as Position["side"],
    structure: r.structure as Position["structure"],
    contracts: num(r.contracts),
    strike: num(r.strike),
    strike_2: numOrUndef(r.strike_2),
    expiry: r.expiry,
    entry_price: num(r.entry_price),
    current_price: num(r.current_price),
    unrealized_pnl: num(r.unrealized_pnl),
    realized_pnl: num(r.realized_pnl),
    delta: num(r.delta),
    gamma: num(r.gamma),
    theta: num(r.theta),
    vega: num(r.vega),
    dte: num(r.dte),
    distance_to_stop: num(r.distance_to_stop),
    distance_to_target: num(r.distance_to_target),
  };
}

export async function getPositions(): Promise<{
  data: Position[];
  meta: SourceAnnotation;
}> {
  if (shouldUseMocks()) return { data: MOCK_POSITIONS, meta: { source: "mock" } };
  try {
    const r = await query<PositionRow>(
      `select id, symbol, side, structure, contracts, strike, strike_2,
              to_char(expiry, 'YYYY-MM-DD') as expiry,
              entry_price, current_price, unrealized_pnl, realized_pnl,
              delta, gamma, theta, vega, dte,
              distance_to_stop, distance_to_target
       from positions
       where status = 'open'
       order by symbol, expiry`,
    );
    return {
      data: r.rows.map(rowToPosition),
      meta: { source: "live" },
    };
  } catch (err) {
    return fallback(err, MOCK_POSITIONS, "positions");
  }
}

// ─── Regime context (Redis) ─────────────────────────────────────────

export async function getRegimeContext(): Promise<{
  data: RegimeContext;
  meta: SourceAnnotation;
}> {
  if (shouldUseMocks()) return { data: MOCK_REGIME, meta: { source: "mock" } };
  const live = await redisGetJSON<RegimeContext>(REDIS_KEY_REGIME);
  if (!live) {
    return {
      data: MOCK_REGIME,
      meta: { source: "mock", reason: "redis-miss" },
    };
  }
  return { data: live, meta: { source: "live" } };
}

// ─── Sleeves ────────────────────────────────────────────────────────

interface SleeveRow {
  sleeve_id: string;
  label: string;
  status: string;
  profit_factor: string | number | null;
  t_stat: string | number | null;
  decay: string | number | null;
  last_evaluated_at: string | null;
}

function rowToSleeve(r: SleeveRow): SleeveState {
  return {
    sleeve_id: r.sleeve_id,
    label: r.label,
    status: r.status as SleeveState["status"],
    profit_factor: r.profit_factor == null ? null : Number(r.profit_factor),
    t_stat: r.t_stat == null ? null : Number(r.t_stat),
    decay: r.decay == null ? null : Number(r.decay),
    last_evaluated_at: r.last_evaluated_at,
  };
}

export async function getSleeves(): Promise<{
  data: SleeveState[];
  meta: SourceAnnotation;
}> {
  if (shouldUseMocks()) return { data: MOCK_SLEEVES, meta: { source: "mock" } };
  try {
    const r = await query<SleeveRow>(
      `select sleeve_id, label, status,
              profit_factor, t_stat, decay,
              to_char(last_evaluated_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                as last_evaluated_at
       from sleeves
       order by sleeve_id`,
    );
    return { data: r.rows.map(rowToSleeve), meta: { source: "live" } };
  } catch (err) {
    return fallback(err, MOCK_SLEEVES, "sleeves");
  }
}

// ─── Decisions ──────────────────────────────────────────────────────

interface DecisionRow {
  id: string;
  sleeve_id: string;
  symbol: string;
  decided_at: string;
  action: string;
  confidence: string | number | null;
  ev_haircut: string | number | null;
  reason: string | null;
}

function rowToDecision(r: DecisionRow): DecisionRecord {
  return {
    id: r.id,
    sleeve_id: r.sleeve_id,
    symbol: r.symbol,
    decided_at: r.decided_at,
    action: r.action as DecisionRecord["action"],
    confidence: r.confidence == null ? null : Number(r.confidence),
    ev_haircut: r.ev_haircut == null ? null : Number(r.ev_haircut),
    reason: r.reason ?? "",
  };
}

export async function getRecentDecisions(
  limit: number,
): Promise<{ data: DecisionRecord[]; meta: SourceAnnotation }> {
  const lim = Math.max(1, Math.min(500, limit));
  if (shouldUseMocks()) {
    return { data: MOCK_DECISIONS.slice(0, lim), meta: { source: "mock" } };
  }
  try {
    const r = await query<DecisionRow>(
      `select id, sleeve_id, symbol,
              to_char(decided_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"') as decided_at,
              action, confidence, ev_haircut, reason
       from decisions
       order by decided_at desc
       limit $1`,
      [lim],
    );
    return { data: r.rows.map(rowToDecision), meta: { source: "live" } };
  } catch (err) {
    return fallback(err, MOCK_DECISIONS.slice(0, lim), "decisions");
  }
}

// ─── Orders ─────────────────────────────────────────────────────────

interface OrderRow {
  id: string;
  symbol: string;
  side: string;
  status: string;
  contracts: number;
  limit_price: string | number | null;
  filled_price: string | number | null;
  submitted_at: string;
  updated_at: string;
  sleeve_id: string | null;
}

function rowToOrder(r: OrderRow): OrderRecord {
  return {
    id: r.id,
    symbol: r.symbol,
    side: r.side as OrderRecord["side"],
    status: r.status as OrderRecord["status"],
    contracts: Number(r.contracts),
    limit_price: r.limit_price == null ? null : Number(r.limit_price),
    filled_price: r.filled_price == null ? null : Number(r.filled_price),
    submitted_at: r.submitted_at,
    updated_at: r.updated_at,
    sleeve_id: r.sleeve_id,
  };
}

const OPEN_STATUSES = ["PENDING", "WORKING", "PARTIAL"] as const;

export async function getOpenOrders(): Promise<{
  data: OrderRecord[];
  meta: SourceAnnotation;
}> {
  if (shouldUseMocks()) return { data: MOCK_OPEN_ORDERS, meta: { source: "mock" } };
  try {
    const r = await query<OrderRow>(
      `select id, symbol, side, status, contracts,
              limit_price, filled_price,
              to_char(submitted_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                as submitted_at,
              to_char(updated_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"') as updated_at,
              sleeve_id
       from orders
       where status = ANY($1::text[])
       order by submitted_at desc`,
      [OPEN_STATUSES],
    );
    return { data: r.rows.map(rowToOrder), meta: { source: "live" } };
  } catch (err) {
    return fallback(err, MOCK_OPEN_ORDERS, "open-orders");
  }
}

export async function getRecentOrders(
  limit: number,
): Promise<{ data: OrderRecord[]; meta: SourceAnnotation }> {
  const lim = Math.max(1, Math.min(500, limit));
  if (shouldUseMocks()) {
    return { data: MOCK_RECENT_ORDERS.slice(0, lim), meta: { source: "mock" } };
  }
  try {
    const r = await query<OrderRow>(
      `select id, symbol, side, status, contracts,
              limit_price, filled_price,
              to_char(submitted_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                as submitted_at,
              to_char(updated_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"') as updated_at,
              sleeve_id
       from orders
       order by submitted_at desc
       limit $1`,
      [lim],
    );
    return { data: r.rows.map(rowToOrder), meta: { source: "live" } };
  } catch (err) {
    return fallback(err, MOCK_RECENT_ORDERS.slice(0, lim), "recent-orders");
  }
}

// ─── Kill switch (Redis) ────────────────────────────────────────────

export async function getKillSwitchState(): Promise<{
  data: KillSwitchState;
  meta: SourceAnnotation;
}> {
  if (shouldUseMocks()) {
    return { data: MOCK_KILL_SWITCH, meta: { source: "mock" } };
  }
  const live = await redisGetJSON<KillSwitchState>(REDIS_KEY_KILL_SWITCH);
  if (!live) {
    return {
      data: MOCK_KILL_SWITCH,
      meta: { source: "mock", reason: "redis-miss" },
    };
  }
  return { data: live, meta: { source: "live" } };
}
