// Bot Decision Replay — type definitions
// Mirrors the parquet schema described in Phase 1 Charles requirements:
//   experiments/sleeve_a/replays/*.parquet
//   columns: [ts, symbol, open, high, low, close, volume, regime,
//             ind_quant_pivots, ind_momentum_cont, ind_reversal, ind_raf,
//             ind_10x, ind_hilo_pro, ind_squeeze_ultra,
//             confluence_score, sleeves_qualified, decision_action,
//             decision_payload_json, ev, kelly_fraction, sizing_dollars,
//             gates_passed, gates_failed, reason]

import type { Sleeve } from "@/lib/types";

export type DecisionAction =
  | "ENTER_LONG"
  | "ENTER_SHORT"
  | "EXIT"
  | "SKIP_NO_SIGNAL"
  | "SKIP_BLOCKED"
  | "NO_OP";

export type IndicatorSignal = "fire" | "hold" | "null";

export interface IndicatorState {
  /** raw value of the indicator at this bar */
  value: number;
  /** signal classification */
  signal: IndicatorSignal;
  /** weight contribution to confluence (0..1) */
  weight: number;
}

export type IndicatorKey =
  | "quant_pivots"
  | "momentum_cont"
  | "reversal"
  | "raf"
  | "ten_x"
  | "hilo_pro"
  | "squeeze_ultra";

export const INDICATOR_KEYS: readonly IndicatorKey[] = [
  "quant_pivots",
  "momentum_cont",
  "reversal",
  "raf",
  "ten_x",
  "hilo_pro",
  "squeeze_ultra",
] as const;

export const INDICATOR_LABELS: Record<IndicatorKey, string> = {
  quant_pivots: "Quant Pivots",
  momentum_cont: "Momentum Continuation",
  reversal: "Reversal Signals",
  raf: "Ready Aim Fire",
  ten_x: "10X Bars",
  hilo_pro: "Hi/Lo Pro",
  squeeze_ultra: "Squeeze Ultra",
};

export interface DecisionPayload {
  side?: "long" | "short";
  strike?: number;
  expiry?: string;
  contracts?: number;
}

export interface ReplayBar {
  ts: number; // unix seconds (UTC)
  symbol: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;

  /** HMM regime classification */
  regime: "trend_up" | "trend_down" | "chop" | "vol_expansion";

  /** indicator state per-bar — keys match INDICATOR_KEYS */
  indicators: Record<IndicatorKey, IndicatorState>;

  /** weighted confluence 0..1 */
  confluence_score: number;
  /** sleeves whose criteria are met by this bar */
  sleeves_qualified: Sleeve[];

  /** the bot's decision at this bar */
  decision_action: DecisionAction;
  decision_payload: DecisionPayload;

  /** EV components */
  ev: number;
  win_rate_prior: number;
  payoff_ratio: number;
  kelly_fraction: number;
  sizing_dollars: number;

  gates_passed: string[];
  gates_failed: string[];

  reason: string;

  /** EMA stack values for the lookback ribbon overlay */
  ema_10: number;
  ema_20: number;
  ema_60: number;
  ema_120: number;
  ema_252: number;
}

export interface ReplayDataset {
  symbol: string;
  timeframe: "1m" | "5m" | "15m" | "1h" | "1d";
  source: "MOCK" | "REAL";
  generated_at: string;
  notes: string;
  bars: ReplayBar[];
}
