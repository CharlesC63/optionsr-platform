// OptionsR Cockpit — shared type definitions
// Single source of truth for the UI <-> mock layer (Phase 1) and
// the future production wire (Phase 2+).

export type RunMode = "backtest" | "live_shadow" | "live";

export type Sleeve = "A" | "B" | "C" | "D";

export type OptionStructure =
  | "long_call"
  | "long_put"
  | "vertical_call"
  | "vertical_put"
  | "iron_condor"
  | "calendar"
  | "diagonal";

export type TradeAction = "BUY_TO_OPEN" | "SELL_TO_OPEN";

export type RecommendationStatus =
  | "live"
  | "executed"
  | "skipped"
  | "expired";

export interface LookbackVote {
  /** e.g. "30d", "90d", "1y", "3y", "5y" */
  window: string;
  /** -1 = bearish, 0 = neutral, +1 = bullish */
  vote: -1 | 0 | 1;
  /** raw model probability 0..1 */
  probability: number;
}

export interface IndicatorConfluence {
  name: string;
  state: "bullish" | "bearish" | "neutral";
  weight: number;
}

export interface TradeRecommendation {
  id: string;
  sleeve: Sleeve;
  symbol: string;
  /** Human-readable structure label e.g. "Long Call", "Bull Call Vertical" */
  structure: OptionStructure;
  /** Headline action verb */
  action: TradeAction;
  contracts: number;
  /** primary leg strike */
  strike: number;
  /** secondary leg strike (verticals/condors) */
  strike_2?: number;
  /** ISO date e.g. "2026-05-28" */
  expiry: string;
  /** mid mark per contract (debit positive, credit negative) */
  mid_price: number;
  /** 0..1 model confidence */
  confidence: number;
  /** raw expected value pre-haircut, dollars per contract */
  ev_raw: number;
  /** post-haircut (slippage + fees + adverse-selection) EV */
  ev_haircut: number;
  /** ensemble votes across lookback windows */
  lookback_votes: LookbackVote[];
  /** indicator confluence summary */
  indicator_confluence: IndicatorConfluence[];
  /** plain-English rationale */
  why_this_trade: string;
  /** ISO timestamp this rec stales out */
  expires_at: string;
  status: RecommendationStatus;
}

export interface Position {
  id: string;
  symbol: string;
  side: "long" | "short";
  structure: OptionStructure;
  contracts: number;
  strike: number;
  strike_2?: number;
  expiry: string;
  entry_price: number;
  current_price: number;
  /** $ unrealized P&L on the open contracts */
  unrealized_pnl: number;
  /** $ realized P&L (partial closes) */
  realized_pnl: number;
  // Greeks per position (aggregate across contracts)
  delta: number;
  gamma: number;
  theta: number;
  vega: number;
  /** days to expiration */
  dte: number;
  /** % distance underlying must move to hit hard stop (negative = above stop) */
  distance_to_stop: number;
  /** % distance underlying must move to hit profit target */
  distance_to_target: number;
}

export interface EVGateResult {
  gate_name: string;
  passed: boolean;
  /** numeric reading for the gate */
  value: number;
  /** threshold required to pass */
  threshold: number;
  /** unit/format hint, e.g. "%", "$", "" */
  unit?: string;
  message: string;
}

export interface ParityIndicatorStatus {
  name: string;
  passed: boolean;
  skipped: boolean;
  parity_rate: number | null;
  note: string;
}

export interface ParityGateStatus {
  run_mode: RunMode;
  /** true if the parity gate currently allows live trading */
  allowed: boolean;
  generated_at: string;
  indicators: ParityIndicatorStatus[];
}

export interface DraftTrade {
  symbol: string;
  structure: OptionStructure;
  action: TradeAction;
  contracts: number;
  strike: number;
  strike_2?: number;
  expiry: string;
  mid_price: number;
}

export interface EVCheckResponse {
  draft: DraftTrade;
  gates: EVGateResult[];
  all_pass: boolean;
  ev_haircut: number;
}

export interface KillSwitchRequest {
  confirm: true;
  reason: string;
}

export interface KillSwitchResponse {
  ok: true;
  triggered_at: string;
  reason: string;
}
