# Sleeve A — The Six Pre-Trade EV Gates

**Phase:** 1 (Research, planning only)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `optionsr_logs/MASTER_LOG.md` critical rules 3 (six EV gates), 4 (50% haircut), 5 (two-sided self-quote), 8 (vega cap)
- `OptionsUltra_Research_Platform_Report.md` §18 (SIG EV/sizing discipline) — source of the gates
- `OptionsR_Rebuild_Master_Plan_v2.md` §10 Gate 7 — gate-implementation quality gate
- `experiments/sleeve_a/003_backtest_design.md` §3 (slippage), §4 (sizing)
- `experiments/sleeve_a/008_kill_conditions.md` — what happens when gates trip in production

---

## 1. Hierarchy and intent

The six pre-trade EV gates run **per trade** at the moment a candidate would be entered. They are **not** the deployment gates (the eight in `OptionsR_Rebuild_Master_Plan_v2.md` §10) — those are run once before a sleeve goes live. The six EV gates run on every single entry the engine considers, both in backtest and in production.

In production, the Risk Agent owns these gates. A trade clears the cockpit submit button only if all six pass green. In backtest, the engine evaluates the same six gates inside the per-event loop (`003_backtest_design.md` §2) and writes pass/fail per gate to the trade row's `gate_results` JSON column.

Per `OptionsR_Rebuild_Master_Plan_v2.md` Gate 7, the implementation lives in `services/risk/gates.py` with 100% test coverage required.

The six gates as they apply to **Sleeve A specifically** are below. Wording is more concrete than the platform-wide rule because Sleeve A's structures (long calls and 30/50Δ debit verticals) have specific math.

## 2. Gate 1 — Positive raw EV

### 2.1 The check

The trade's raw expected value, computed from the four-input EV formula (`OptionsUltra` §18.3), must be > 0:

```
EV_raw = P_win × W − P_loss × L − C
```

where:
- `P_win` is the modeled win probability of the trade (i.e., probability of hitting the upper barrier before the lower or time barrier).
- `W` is the dollar gain at upper-barrier hit = `triple_barrier_upper × debit × contracts × 100` (where 100 is the contract multiplier).
- `P_loss = 1 − P_win`.
- `L` is the dollar loss at lower-barrier or time-barrier exit = `triple_barrier_lower × debit × contracts × 100`.
- `C` is the friction = `2 × commission_per_contract × contracts + spread_crossing` (round-trip).

### 2.2 P_win sourcing

`P_win` is computed at trade evaluation time as a **base-rate lookup**:

- For each `(structure, dte_bucket, iv_pct_bucket, confluence_count)` combination, the engine maintains a base-rate table (built from training-fold trades during walk-forward, frozen for OOS).
- Buckets:
  - DTE: {30-45, 45-60, 60-75, 75-90}
  - IV percentile: {0-30, 30-60, 60-80}
  - Confluence: {4, 5, 6}
- The lookup yields a `P_win` ∈ [0, 1]. If the bucket has < 30 training-fold trades, the lookup falls back to the structure-level prior (0.55 for long-call, 0.50 for vertical) per `OptionsUltra` §18.4.

This base-rate-table approach is novel to this design (the legacy plan implicitly used a single 0.55 number). Justification: per `OptionsUltra` §18.3, the `P_win` input must be "defensible from data." A bucketed base rate is more defensible than a single number.

### 2.3 Pass criterion

`EV_raw > 0`. Strictly positive. Zero-EV trades are refused (no-trade-ledger reason: `ev_raw_zero_or_negative`).

### 2.4 Sleeve A specifics

Long calls and debit verticals both pass through the same formula. For long calls held to upper-barrier exit, `L` is bounded by the debit (you cannot lose more than the debit). The formula's `L` value uses `triple_barrier_lower × debit` — not the full debit — because the engine exits at the −50% stop, not at expiry.

## 3. Gate 2 — Positive haircut EV (haircut depth = 50%)

### 3.1 The check

Per `MASTER_LOG.md` critical rule 4 and `OptionsUltra` §18.7 gate 5: assume edge is 50% of estimate; trade must still be positive EV.

Implementation per `003_backtest_design.md` §3.3 (corrected formulation):

```
P_break_even = (L + C) / (W + L)
edge = P_win − P_break_even
edge_haircut = 0.5 × edge
P_win_haircut = P_break_even + edge_haircut
EV_haircut = P_win_haircut × W − (1 − P_win_haircut) × L − C
```

This halves the edge (P_win − P_break_even), not the win probability itself. It is the mathematically clean version of "assume your edge is half what you think."

### 3.2 Pass criterion

`EV_haircut > 0`. Strictly positive.

### 3.3 Sleeve A specifics

The haircut is the most punishing gate for marginal-confluence (4-of-6) trades. Empirically, expected haircut-EV scales with confluence:

- Confluence 6, IV pct < 30: very likely passes (largest edge, smallest haircut consequence).
- Confluence 4, IV pct 60–80: marginal, often fails — the friction dominates the residual edge.

This is desired behavior. The haircut gate is the SIG-style honesty test: thin trades get refused, fat trades get sized.

## 4. Gate 3 — Two-sided self-quote check

### 4.1 The check

Per `MASTER_LOG.md` critical rule 5 and `OptionsUltra` §18.6: could you sell this contract at the price you're paying for it? If the bid-offer you would quote yourself is wider than ±15% of the current market, you do not have an opinion sharp enough to trade.

Implementation:

```
self_bid = your_estimated_fair_value_lower_bound
self_ask = your_estimated_fair_value_upper_bound
market_mid = (NBBO_bid + NBBO_ask) / 2

Pass if:
    self_bid >= market_mid × 0.85
    AND
    self_ask <= market_mid × 1.15
    AND
    self_bid < self_ask  (sanity)
```

### 4.2 How `self_bid` and `self_ask` are computed in Sleeve A

The engine computes:

```
self_fair_value = base_rate_p_win × triple_barrier_upper × debit
                  + (1 − base_rate_p_win) × (−triple_barrier_lower × debit)
                  − friction_per_contract
```

That is the per-contract expected payoff. Then:

```
self_bid = self_fair_value − 0.075 × debit
self_ask = self_fair_value + 0.075 × debit
```

The ±7.5% half-spread × 2 = 15% full-spread, matching `OptionsUltra` §18.6.

If `self_bid > self_ask`, something is wrong with the inputs (P_win > 1 or W < 0); fail closed.

### 4.3 Pass criterion

The market mid must be inside [self_bid, self_ask]. If it's outside (i.e., the market is pricing the contract more aggressively than your fair value range), you are buying into a chain that is already pricing in your edge — there is nothing for you to capture, and the trade is refused.

### 4.4 Sleeve A specifics

For long calls in low-IV regimes, this gate rarely binds — the chain is typically "cheap" relative to your bullish view. For long calls in high-IV regimes, this gate binds often: the market has already priced the bullish move, and your fair value range sits below the market mid. This is the gate that prevents Sleeve A from chasing already-extended moves.

For debit verticals, the gate is more nuanced. The vertical's max gain is capped (strike width − debit) and the chain often prices the spread close to fair. The gate is effectively asking "would I sell this spread at this price?" If the chain is at the high end of your range, refuse.

## 5. Gate 4 — IV-vega cap (1% bankroll per IV-vega point)

### 5.1 The check

Per `MASTER_LOG.md` critical rule 8: total long vega across the book ≤ 1% of bankroll per IV point. On $6K, that is $60 of long vega per IV point.

This is a **book-level** constraint, evaluated per trade as: would entering this trade push the book's total long vega (per IV pt) above $60?

Implementation:

```
current_book_vega_per_iv_pt = sum(open_position.vega_per_contract × open_position.contracts) over all open positions
candidate_vega_per_iv_pt = candidate.vega_per_contract × candidate.contracts
new_book_vega_per_iv_pt = current_book_vega_per_iv_pt + candidate_vega_per_iv_pt

Pass if:
    new_book_vega_per_iv_pt <= 60  (== 1% × $6,000)
```

### 5.2 Adjusting contract count

If the candidate at its desired contract count would breach the cap, the engine reduces contracts by the maximum amount that fits, and re-evaluates Gates 1–3 at the new (smaller) size. If the trade still passes 1, 2, 3 at reduced size, it proceeds. If the reduced size would be < 1 contract, the trade is refused with reason `vega_budget_exhausted`.

### 5.3 Sleeve A specifics

Long ATM calls at 60 DTE are vega-heavy. A typical 50Δ call on a $100 stock has vega ~ $0.20 per IV pt per contract. Five contracts = $1.00 per IV pt. With the $60 cap, the book can hold at most ~60 such contracts simultaneously — which would be ~$30,000 of notional, ~5× the $6K bankroll, which is impossible under the per-name 5% cap anyway. So in practice the vega cap rarely binds **inside Sleeve A** at $6K.

The cap binds when (a) Sleeve A book is full of long-vol exposure AND (b) other sleeves' vega is added on top. In v1 only Sleeve A is active for the first week, so this gate is rarely binding in week 1. After week 5 (full sleeve roster), the gate becomes the dominant book-shape constraint.

For backtest, the gate is implemented identically. It will occasionally bind even at $6K when Optuna picks larger DTE targets (90-day options are vega-heaviest).

## 6. Gate 5 — Spread/mid ratio cap

### 6.1 The check

Trade is refused if the entry leg's `spread_pct_mid > 0.05` (5% of mid).

```
Pass if:
    long_leg.spread_pct_mid <= 0.05
    AND, for verticals:
        short_leg.spread_pct_mid <= 0.10
```

The asymmetry (5% on long, 10% on short for verticals) reflects that the long leg dominates the entry cost; the short leg's spread is partially internalized by the spread structure.

### 6.2 Sleeve A specifics

The OLU pre-filter (`002_data_spec.md` §2.2) already requires ATM front-month spread ≤ 5% on the underlying. By the time a Sleeve A trade is being evaluated, the underlying is OLU-clean — but the **specific contract** (specific expiry, specific strike) the engine wants may not be.

Common failure modes:
- Far-OTM strike on the short leg of a vertical: spread balloons.
- Quarterly expiry weeks where weekly chains are thin: spread balloons.
- Pre-FOMC days where market makers widen quotes: spread balloons.

When this gate fails, the engine attempts a one-step reselection:
1. Try the next-DTE expiry (within ±15 days of target).
2. Try the next-Δ strike (e.g., 0.45 instead of 0.50).
3. If neither passes, refuse with `spread_too_wide`.

### 6.3 Refusal vs sizing-down

This gate is binary — it does not size down. A wide spread cannot be "fixed" by buying fewer contracts; the friction is per-contract. Refuse and log.

## 7. Gate 6 — Time-of-day window

### 7.1 The check

Sleeve A entries are restricted to:

- **EOD primary cadence** — bar close at 16:00 ET, evaluated post-market and submitted as a market-on-open or limit order for next session.
- **Intraday 15m refinement window** — 10:00 ET to 15:30 ET (excludes the noisy first 30 minutes and the last 30 minutes).

Trades attempted outside this window are refused with reason `time_window_closed`.

### 7.2 Why these windows

- First 30 minutes (09:30–10:00): post-open price discovery, wide quotes, low liquidity at most strikes. Sleeve A is a swing strategy; entering into open-volatility costs more in slippage than the early entry edge captures.
- Last 30 minutes (15:30–16:00): markets thin out as MMs square. Quotes widen. Sleeve A's signal is daily-close-driven — wait for the 16:00 close.
- 16:00–09:30 next day: closed (no quotes).

EOD entries are submitted as next-session opens; the engine assumes a 09:35 fill at the next session's mid (or 0.7-mark-to-mid stress). This is a separate fill-model assumption from the intraday entries.

### 7.3 Sleeve A specifics

The Sleeve A scan emits at EOD primarily (`sleeve_scan_designs.md` §3 cadence line). The intraday-15m refinement is for entries that warrant a same-day fill — e.g., a strong breakout that happens at 11:00 ET shouldn't wait to 16:00. The window 10:00–15:30 is the safe zone for those.

This gate matches `sleeve_scan_designs.md` open question 2 (intraday window). Charles owns the final call on the exact cutoffs.

## 8. Gate evaluation order

In production:

```
candidate → Gate 5 (spread)        ← cheapest to evaluate
         → Gate 6 (time)
         → Gate 4 (vega)
         → Gate 1 (raw EV)
         → Gate 2 (haircut EV)
         → Gate 3 (two-sided quote)  ← most computation
         → Risk Agent sizing → Submit
```

Ordering by cost: cheap binary gates first (spread, time), then lookup gates (vega budget), then EV computations. Each gate that fails short-circuits the rest with the no-trade reason. Gate 3 is last because it requires the same fair-value computation as Gate 2 plus a quote-spread comparison.

## 9. Logging and observability

For each entry attempt, the trade row's `gate_results` JSON column captures:

```json
{
  "gate_1_ev_raw":         {"pass": true,  "value": 0.085,   "threshold": 0.0},
  "gate_2_ev_haircut":     {"pass": true,  "value": 0.022,   "threshold": 0.0},
  "gate_3_self_quote":     {"pass": true,  "self_bid": 0.92, "self_ask": 1.08, "market_mid": 1.00},
  "gate_4_vega_budget":    {"pass": true,  "book_vega": 22.5, "candidate_vega": 4.2, "cap": 60},
  "gate_5_spread":         {"pass": true,  "long_pct": 0.028, "short_pct": null,  "cap": 0.05},
  "gate_6_time_window":    {"pass": true,  "ts": "2024-03-15T15:00:00-04:00"}
}
```

This is the same payload the cockpit shows in the trade card per `MASTER_LOG.md` Cockpit Spec §1.

## 10. Stress and ablation tests

For Sleeve A's Phase 2 validation:

1. **Per-gate ablation.** Re-run the backtest with each gate disabled in turn. Report change in Sharpe, hit rate, and tail loss. Useful gates produce a Sharpe drop when removed.
2. **Haircut depth sensitivity.** Re-run with haircut depths 0.25, 0.50, 0.75. Sharpe should be a roughly monotone function of haircut depth — non-monotonicity is a flag.
3. **Self-quote spread sensitivity.** Re-run with self-quote half-spread at 5%, 7.5%, 10%, 15%. The 7.5% default should be in the middle of the robustness curve.

These are reported alongside the headline backtest in the run summary, not part of the Gate evaluation itself.

## 11. Open questions Charles must close

1. **P_win base-rate bucketing (§2.2).** Is the proposed bucket grid the right granularity? Buckets too coarse → blunt; too fine → low n per bucket and high noise.
2. **Haircut formulation (§3.1).** The "edge halved" formula is mathematically clean. Alternative: "P_win halved" is simpler but harsher. Default is edge halved. Confirm.
3. **Self-quote ±7.5% half-spread.** Confirm or adjust.
4. **Spread/mid cap 5% on long, 10% on short.** Confirm.
5. **Time window 10:00–15:30.** Open question 2 in `sleeve_scan_designs.md`. Confirm.
6. **Gate ordering.** Confirm — does Charles want Gate 3 (two-sided quote) earlier in the order?
7. **Should Gate 4 (vega) be a soft cap with sizing-down, or hard refuse?** Default is sizing-down then re-eval. Confirm.
