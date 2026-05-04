// Live-data type definitions — consumed by the live API routes and the
// dashboard / sleeves pages. Kept separate from `lib/types.ts` (which
// is the canonical UI vocabulary) to make the live-vs-mock surface
// area explicit.

export interface RegimeContext {
  /** ISO timestamp of the most recent classification */
  generated_at: string;
  /** HMM-derived regime tag */
  regime: "trend_up" | "trend_down" | "chop" | "vol_expansion" | "unknown";
  /** Current GEX sign / magnitude (negative-gamma flag is critical for I39 etc) */
  gex_state: "positive_gex" | "negative_gex" | "neutral";
  /** Optional confidence reading 0..1 */
  confidence?: number;
  /** Free-form note from the classifier */
  note?: string;
}

export interface SleeveState {
  /** sleeve id, e.g. "A2", "I39", "B4" */
  sleeve_id: string;
  /** human label, e.g. "Bear Scanner" */
  label: string;
  /** current operational status */
  status: "armed" | "paused" | "decayed" | "disabled";
  /** rolling profit_factor over the last N folds */
  profit_factor: number | null;
  /** rolling t_stat */
  t_stat: number | null;
  /** decay score 0..1 — higher means more decay */
  decay: number | null;
  /** last evaluation timestamp */
  last_evaluated_at: string | null;
}

export interface DecisionRecord {
  id: string;
  sleeve_id: string;
  symbol: string;
  /** ISO timestamp the decision fired */
  decided_at: string;
  /** decision verb */
  action:
    | "ENTER_LONG"
    | "ENTER_SHORT"
    | "EXIT"
    | "SKIP_NO_SIGNAL"
    | "SKIP_BLOCKED"
    | "NO_OP";
  confidence: number | null;
  ev_haircut: number | null;
  reason: string;
}

export interface OrderRecord {
  id: string;
  symbol: string;
  side: "BUY" | "SELL";
  status:
    | "PENDING"
    | "WORKING"
    | "FILLED"
    | "PARTIAL"
    | "CANCELLED"
    | "REJECTED";
  contracts: number;
  limit_price: number | null;
  filled_price: number | null;
  /** ISO timestamp */
  submitted_at: string;
  updated_at: string;
  /** strategy / sleeve that generated the order */
  sleeve_id: string | null;
}

export interface KillSwitchState {
  /** true when trading is halted */
  active: boolean;
  /** ISO timestamp of the last state change */
  changed_at: string;
  /** free-form reason from the operator or system */
  reason: string;
  /** who/what flipped it */
  source: "operator" | "system" | "unknown";
}
