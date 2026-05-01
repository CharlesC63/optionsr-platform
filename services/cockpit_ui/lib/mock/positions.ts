import type { Position } from "@/lib/types";

// Three open positions with mixed P&L state — winner, loser, near-target.
export const MOCK_POSITIONS: Position[] = [
  {
    id: "pos_aapl_20260516_185c",
    symbol: "AAPL",
    side: "long",
    structure: "long_call",
    contracts: 3,
    strike: 185,
    expiry: "2026-05-16",
    entry_price: 4.2,
    current_price: 6.85,
    unrealized_pnl: 795.0, // (6.85 - 4.20) * 3 contracts * 100
    realized_pnl: 0,
    delta: 0.62 * 3 * 100, // aggregate delta in $-units
    gamma: 0.045 * 3 * 100,
    theta: -0.08 * 3 * 100,
    vega: 0.21 * 3 * 100,
    dte: 15,
    distance_to_stop: -8.4, // % move to hit stop
    distance_to_target: 3.2,
  },
  {
    id: "pos_tsla_20260523_240p",
    symbol: "TSLA",
    side: "long",
    structure: "long_put",
    contracts: 2,
    strike: 240,
    expiry: "2026-05-23",
    entry_price: 7.5,
    current_price: 5.9,
    unrealized_pnl: -320.0, // (5.90 - 7.50) * 2 * 100
    realized_pnl: 0,
    delta: -0.41 * 2 * 100,
    gamma: 0.038 * 2 * 100,
    theta: -0.12 * 2 * 100,
    vega: 0.27 * 2 * 100,
    dte: 22,
    distance_to_stop: -2.1,
    distance_to_target: 6.8,
  },
  {
    id: "pos_amd_20260606_175_180c",
    symbol: "AMD",
    side: "long",
    structure: "vertical_call",
    contracts: 5,
    strike: 175,
    strike_2: 180,
    expiry: "2026-06-06",
    entry_price: 1.4,
    current_price: 1.95,
    unrealized_pnl: 275.0, // (1.95 - 1.40) * 5 * 100
    realized_pnl: 180.0, // partial close booked
    delta: 0.28 * 5 * 100,
    gamma: 0.012 * 5 * 100,
    theta: -0.04 * 5 * 100,
    vega: 0.09 * 5 * 100,
    dte: 36,
    distance_to_stop: -5.3,
    distance_to_target: 1.8,
  },
];
