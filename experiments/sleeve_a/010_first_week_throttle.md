# Sleeve A — First-Week Single-Sleeve Throttle (v1 Operational Plan)

**Phase:** 1 (Research, planning only — but informs Phase 2 operations directly)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `optionsr_logs/MASTER_LOG.md` rules 10 (deploy live without paper), 11 (post-v1 paper mandatory), 12 (first-week throttle), 13–16 (kill switch, daily auto-halt, hard cap, live shadow)
- `optionsr_logs/specs/sleeve_scan_designs.md` §3 (Sleeve A v1 launch sleeve)
- `experiments/sleeve_a/000_overview.md` §4 (why Sleeve A is the launch sleeve)
- `experiments/sleeve_a/008_kill_conditions.md`
- `experiments/sleeve_a/009_validation_checklist.md` §3.6 (Gate 6 v1 substitute)

---

## 1. Purpose

Per `MASTER_LOG.md` rule 12: only one sleeve is active for the first 5 trading days post-cutover. Sleeve A is the chosen sleeve (per `sleeve_scan_designs.md` §3 and `MASTER_LOG.md` 2026-04-30 22:25 entry).

The throttle is the operational substitute for the waived 4-week paper-trade gate (`MASTER_LOG.md` rule 10). It is also the empirical bridge between Phase 2 (backtest pass) and Phase 3 (full sleeve roster).

## 2. Throttle parameters

### 2.1 Active sleeves

| Day | Sleeves active | Notes |
|---|---|---|
| 1–5 | Sleeve A only | v1 launch |
| 6 | Sleeve A + Sleeve B3-Ensemble | Per `MASTER_LOG.md` 2026-04-30 22:25 — Day 6 adds B3-Ensemble |
| Week 2 | + A2 + D | |
| Week 5+ | + 0DTE after observed P&L review | |
| Sleeve M | Event-driven, never first 2 weeks | |

This doc covers days 1–5 only. Subsequent expansions are out of scope (handled in their own sleeve research packages).

### 2.2 Per-day Sleeve A trade limits

- **Maximum entries per day:** **1**.
- **Per-name hard cap:** $300 (`MASTER_LOG.md` rule 15).
- **Per-day risk cap:** 2% bankroll = $120 (rule 14, global daily auto-halt).
- **Effective max risk per day in week 1:** $120 (the global cap), so even with one trade it is bounded.

The "1 entry per day" cap is **tighter than what backtest would pick** (a strong day might surface 3 candidates). The reason: in week 1 we are observing fill quality and gate behavior, not maximizing throughput. One trade per day is enough data to see a per-trade trace cleanly.

If multiple candidates fire on the same day, candidate ranking from `003_backtest_design.md` §5.4 picks one:
1. Confluence count descending.
2. Trend ensemble score descending.
3. ATR / close ascending.

The remaining candidates are written to the no-trade ledger with reason `week1_throttle_max_one_trade`.

### 2.3 Position structure restrictions in week 1

- **Long calls only.** Debit verticals are deferred to week 2.
- **DTE 45–60.** No 90-DTE weekly-stack entries in week 1 (those have 60-day time barriers and we want exits inside the throttle window or shortly after).
- **One-leg entries only.** Multi-leg orders introduce additional fill complexity that we defer.

This is a **simplification** of the backtest's full structure-selection logic (`003_backtest_design.md` §6). Justification: the backtest must confirm long-call performance at IV pct < 30 — and Charles can pick week-1 trades that are in that regime explicitly.

### 2.4 Charles end-of-session review

Every trading day at **16:30 ET**, Charles spends 15–20 minutes on:

1. **Trade post-mortem** (if Sleeve A entered a trade today):
   - Modeled fill vs actual fill (was slip > 25%?).
   - Gate-by-gate snapshot at entry (does any gate look mis-firing?).
   - Live shadow log entry (does the system's "what would have happened" match the actual?).
2. **No-trade ledger review** (always):
   - Skim today's no-trade rows. Were any refusals surprising?
   - Specifically: were any candidates that "should have" cleared blocked by a gate? If so, debug.
3. **Indicator parity sanity** (always):
   - Pull one symbol's daily indicator state. Cross-check against TOS chart visually. Confirm > 99% parity.
4. **Kill-condition counters** (always):
   - Consecutive-loss counter (§2.3 of kill conditions).
   - Drawdown vs sleeve peak (§2.4).
   - Trailing-50 EV haircut mean (§2.6).
5. **Decision** for tomorrow:
   - Continue throttle as-is.
   - **Tighten:** require confluence ≥ 5 instead of ≥ 4; reduce per-day cap to 0 entries.
   - **Pause:** Sleeve A enters paused state until reviewed.
   - **Manual kill:** if a structural problem is detected.

The decision is logged at `experiments/sleeve_a/results/v1_first_week_review.md` — one section per day, plus a final day-5 summary.

## 3. Triggers to extend or contract the throttle

### 3.1 Extend the throttle (i.e., delay Day-6 B3-Ensemble add)

If any of the following hold at end of day 5:

- Sleeve A has had **2+ losing days** out of 5.
- Live-shadow log diverges from actual trades by > 25% in P&L (modeling problem).
- Any IBKR fill diverged from modeled fill by > 25%.
- Any kill condition (`008_kill_conditions.md`) fired during week 1.
- Any of the 6 EV gates was tripped on a trade that nonetheless executed (gate-bypass bug).
- Charles flags any one trade as "logically wrong" in review.

→ Throttle extends another 5 trading days. B3-Ensemble add postponed. Re-evaluate at day 10.

### 3.2 Contract the throttle (i.e., expand earlier)

If all of the following hold at end of day 5:

- Sleeve A had ≥ 3 winning days out of 5 OR cumulative PnL > $0.
- Live shadow log matches actual within 10%.
- IBKR fills match modeled within 10%.
- No kill condition fired.
- All gates behaved correctly in review.
- Charles signs off explicitly with no flags.

→ Day 6 proceeds as scheduled (B3-Ensemble adds). Sleeve A's per-day cap relaxes from 1 trade to 2 trades.

### 3.3 Default path

Neither extend nor contract: continue Day 6 as scheduled with the same per-day cap as week 1 (1 entry/day) for Sleeve A. This is the **conservative default** — if the day-5 review is mixed, we do not expand the throttle.

### 3.4 Hard kill triggers in week 1

If any of the following fires at any point during week 1, Sleeve A is killed (not paused) per `008_kill_conditions.md` §3.2:

- Cumulative week-1 loss exceeds 5% of bankroll = $300.
- Two consecutive sessions with > 1% bankroll loss attributed to Sleeve A.
- Any IBKR fill that diverged from modeled fill by > 25%.
- Any data integrity issue (parity gate flap, missing bar, etc.).
- Any gate bypass.

Manual kill via cockpit kill button (`MASTER_LOG.md` rule 13).

## 4. Day-by-day operating runbook

### Day 0 (cutover day, no trading)

- 16:00 ET prior session: confirm all parity-gate green, no-trade ledger schema deployed, kill switch tested, live shadow logger deployed and writing rows on the prior day.
- 17:00–18:00 ET: cutover deploy. Deploy `feat/sleeve-a-research` ⊕ Phase 2 backtest results to live. Sleeve A activated. All other sleeves disabled in feature flags.
- 18:30 ET: smoke test — manually trigger one cockpit recommendation evaluation on a known-aligned symbol; verify all 6 gates, sizing, and IBKR connection round-trip. No actual order submitted.

### Days 1–5 (active trading)

- 09:30 ET: Sleeve A scan re-runs from EOD prior; emits candidates if any. Cockpit shows candidates with confidence scores.
- 09:35–10:00 ET: review the morning's recommendations. Submit at most one if all gates clear and Charles is comfortable. EOD-emitted candidates are submitted as next-session opens; entries inside the day at 10:00–15:30 ET window per `007_ev_gates.md` §7.
- 16:00 ET: market close.
- 16:15 ET: scan re-runs (post-EOD primary cadence, `sleeve_scan_designs.md` §3).
- 16:30 ET: Charles end-of-session review (15–20 min) per §2.4.
- 17:00 ET: review log written to `v1_first_week_review.md`.

### Day 5 end-of-session

- Same 16:30 review as days 1–4, **plus** the week-1 summary:
  - Total trades: N.
  - Winning days: W; Losing days: L; Flat days: F (W + L + F = 5).
  - Cumulative PnL.
  - Modeled vs actual slippage delta distribution.
  - Gate-trip frequency by gate (which gate refused most often?).
  - Kill-condition counter values at end of week.
- Decision: extend / contract / continue per §3.
- Sign-off in `experiments/sleeve_a/signoffs.parquet` Gate 6 row (per `009_validation_checklist.md` §3.6).

## 5. Live shadow logging during throttle

Per `MASTER_LOG.md` rule 16: every system recommendation also writes a "what would have happened" log alongside actual trade.

For week 1, **two shadow logs** are produced for cross-validation:

### 5.1 "Without throttle" shadow

What Sleeve A *would* have done if the per-day cap was not 1 trade. This shows the cost of the throttle in terms of foregone EV. Useful for week-1 review: if the throttle cost us $200 of expected PnL by skipping candidates, that is the price of being cautious — quantified.

### 5.2 "Pure-paper" shadow

What Sleeve A would have done *with* the throttle but *without* the IBKR fill model — i.e., assuming mid-fills always. This shows the IBKR-fill cost. If actual cumulative PnL diverges from the "pure-paper" shadow by > 30%, fills are worse than modeled and the engine's slip model needs revision.

Both shadow logs are stored at `experiments/sleeve_a/results/{run_id}/shadow_without_throttle.parquet` and `.../shadow_pure_paper.parquet`.

## 6. What Day 6 looks like (for context)

Per `MASTER_LOG.md` 2026-04-30 22:25:

- Day 6: Sleeve A + Sleeve B3-Ensemble both active.
- Each sleeve: 1 entry/day cap **carries forward** (we do not double the budget when adding a sleeve).
- Charles end-of-session review continues every day for 5 more days (week 2).
- B3-Ensemble's own first-week-throttle plan is documented in its own research package.

If at end of week 2 (day 10) the cumulative result is positive and all gates behaved, sleeve A's per-day cap relaxes from 1 → 3 entries/day per `OptionsR_Rebuild_Master_Plan_v2.md` §11.1 Phase 1 expectations.

## 7. Risk modeling for week 1 expected outcome

Heuristic estimate, NOT a backtest result:

- 5 trading days × 1 entry/day max = at most 5 trades.
- With the legacy 57.9% hit rate (`OptionsUltra` §17.2) and triple-barrier upper +60% / lower −50% on a $300-max debit:
  - Expected per-trade PnL ≈ 0.579 × ($300 × 0.6 × 0.125) − 0.421 × ($300 × 0.5 × 0.125) − $1.30 friction ≈ $13 − $8 − $1.30 ≈ +$3.70.
  - Wait — the eighth-Kelly sizing means contract count is small. On $6K, an eighth-Kelly call trade is typically 1-2 contracts depending on Kelly_full. Let's be more concrete: 1 contract × $3.00 debit × 100 = $300 max risk = 100% of per-name cap, but eighth-Kelly might only justify 0.3 contracts which rounds to 1.
  - Expected per-trade PnL on 1 contract: 0.579 × ($3.00 × 0.6 × 100) − 0.421 × ($3.00 × 0.5 × 100) − $1.30 ≈ +$104 − $63 − $1.30 ≈ +$40.
- Over 5 trades: ~+$200 expected, with std ~ √5 × per-trade std ≈ ~$300.
- 95% CI: roughly [−$300, +$700].

So the expected outcome of week 1 is a small profit with wide variance. A loss of $300 is within 1σ; a loss of $600 is 2σ and triggers the §3.4 hard-kill threshold.

This is a sanity check, not a forecast. The actual result is what it is.

## 8. Cockpit configuration during week 1

Per `MASTER_LOG.md` Cockpit Spec (lines 155+):

- **Column 1 (Live Trade Recommendations Feed):** Sleeve A only. B3-Ensemble watch list deferred to day 6.
- **Column 2 (Active Positions + Greeks):** any open Sleeve A positions.
- **Column 3 (Discretionary Construction):** **disabled in week 1**. Force-execute path locked. Justification: discretionary can wait until the systematic loop is verified.

Configuration via feature flags:
- `sleeve.A.enabled = true`
- `sleeve.B3.enabled = false`  (becomes true day 6)
- `sleeve.A2.enabled = false`
- `sleeve.D.enabled = false`
- `sleeve.0dte.enabled = false`
- `sleeve.M.enabled = false`
- `cockpit.discretionary.enabled = false`
- `risk.discretionary.live_enabled = false` (per `OptionsR_Rebuild_Master_Plan_v2.md` §4.4)
- `risk.daily_auto_halt_pct = 0.02`
- `risk.per_name_cap_dollars = 300`
- `risk.per_sleeve_cap_pct = 0.25`
- `risk.vega_cap_pct_per_iv_pt = 0.01`
- `risk.kelly_tier = "eighth"`

## 9. Documentation and audit trail

By end of day 5, the following must exist:

| File | Purpose |
|---|---|
| `experiments/sleeve_a/results/v1_first_week_review.md` | Day-by-day Charles review log + day-5 summary |
| `experiments/sleeve_a/signoffs.parquet` | Gate 6 sign-off row written |
| `data/no_trade_ledger.parquet` | Populated with week-1 refusals |
| `data/trades.parquet` | Populated with week-1 entries (and exits where they've closed) |
| `experiments/sleeve_a/results/{run_id}/shadow_without_throttle.parquet` | Counterfactual shadow |
| `experiments/sleeve_a/results/{run_id}/shadow_pure_paper.parquet` | Counterfactual shadow |
| At least one OTel trace URL committed to `docs/runbook.md` for one Sleeve A entry | Gate 8 evidence |

All must be referenceable from the Phase-2 launch report.

## 10. Failure modes and recovery

| Symptom | Action |
|---|---|
| First trade IBKR submission fails (auth, connection, etc.) | Disable Sleeve A. Debug. Re-cutover when fixed. |
| First trade fills at a price > 25% off mid | Disable Sleeve A. Audit the fill model. Adjust slip constant. Re-cutover. |
| One of the 6 EV gates fails to evaluate (NaN, exception) | Disable Sleeve A. Audit gates code. Re-cutover when fix is unit-tested. |
| Daily auto-halt triggers (−2% bankroll = −$120) | All sleeves halted. Manual re-enable next morning required. Investigate cause before re-enabling. |
| Charles end-of-session review uncovers a logic error | Manual kill switch. Disable Sleeve A. Re-cutover only after fix is unit-tested AND a fresh walk-forward fold confirms the fix doesn't break anything. |

## 11. Open questions Charles must close

1. **Per-day max entries = 1.** Confirm or relax to 2 (e.g., 1 morning + 1 afternoon).
2. **Long-call-only structure restriction.** Confirm or allow debit verticals if IV is in the 30–60 percentile band.
3. **DTE 45–60 restriction.** Confirm or widen to 30–75.
4. **Discretionary column 3 disabled.** Confirm.
5. **Hard kill at 5% week-1 cumulative loss.** Confirm or adjust (4%? 6%?).
6. **Day-6 expansion default — proceed if neutral.** Confirm or default to extend on neutral.
7. **Charles's review window** 16:30 ET — confirm timing.
