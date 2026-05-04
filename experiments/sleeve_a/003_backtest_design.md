# Sleeve A — Backtest Design

**Phase:** 1 (Research, planning only)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `experiments/sleeve_a/001_hypothesis.md` — hypothesis being tested
- `experiments/sleeve_a/002_data_spec.md` — data the engine consumes
- `optionsr_logs/MASTER_LOG.md` decision 11 (indicator parity), critical rules 4 (50% EV haircut), 7 (eighth-Kelly), 8 (sizing caps), 15 ($300 hard cap)
- `OptionsUltra_Research_Platform_Report.md` §17 (signal hierarchy), §18 (SIG EV/sizing)
- `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.5 (legacy validation plan)
- `optionsr_logs/specs/sleeve_scan_designs.md` §3 (Sleeve A scan)

---

## 1. Engine type and rationale

**Engine:** vectorized event-driven hybrid in `libs/optionsr_bt/`. Phase 0 stub today; Phase 2 to be wired.

The hybrid model:

- **Vectorized layer** — indicator computation, ensemble scoring, scan-level filtering, and feature column materialization run on the full panel via numpy/pandas/numba. This is fast and the result is the candidate set per (symbol, bar_close_ts).
- **Event-driven layer** — once the candidate set is known, each candidate is processed as a discrete event: chain snapshot loaded, structure selected, EV gates evaluated, sizing applied, fills simulated, exits managed, and triple-barrier exit logic resolved. This is where look-ahead bugs are easiest to introduce in pure-vectorized engines, and the per-event loop is worth the speed cost for correctness.

Ground rule: every per-event computation is a function of (state, candidate_row) — the engine does not hold any future bar data in scope at the time of event processing. CI tests verify this with the "future shadow" injection from `002_data_spec.md` §10.6.

## 2. Workflow per backtest run

```
Load universe (per year) and OLU pre-filters
     ↓
Load bars (daily + 15m) and indicator features
     ↓
Compute multi-lookback ensemble columns
     ↓
Apply 8 sleeve scan gates (see 000_overview.md §8)
     ↓
Emit candidate stream: (symbol, bar_close_ts, scan_state)
     ↓
For each candidate:
  - Load options chain snapshot at bar_close_ts
  - Select structure per §6 rules
  - Compute pre-trade EV (raw + 50% haircut)
  - Apply 6 EV gates (see 007_ev_gates.md)
  - Apply Risk Agent sizing logic (eighth-Kelly + caps)
  - If gate-passed and size > 0: simulate entry fill
  - Track open position; manage daily until exit per triple-barrier
  - On exit: write trade row with full attribution
     ↓
Aggregate per-fold metrics; write to WalkForwardResults
```

Every candidate that gets evaluated but does not become a trade still writes a row to the **no-trade ledger** with the reason (which gate failed, which sizing cap binding). Per `OptionsR_Rebuild_Master_Plan_v2.md` Gate 7, the no-trade ledger must be operational during the paper period and is therefore a Phase 2 deliverable.

## 3. Slippage and friction model

This is the part of the engine where small errors compound to wrong answers. Modeled in two layers.

### 3.1 Spread crossing

- **First cut (default fill):** trades fill at **mid** of bid/ask at `bar_close_ts`. This is the optimistic case and the result must clear gates here before any stress run is reported.
- **Stress fill:** trades fill at **0.7 × mark-to-mid** — i.e., the engine pays 70% of the half-spread on top of mid for a buy, and receives mid − 0.7 × half_spread on a sell. Symmetric on entry and exit.
- **Wide-spread refusal:** if `spread_pct_mid > 0.10` at the entry bar, the trade is refused — this is independent of the per-trade EV gate spread cap, which is tighter (see `007_ev_gates.md` §5).

Open question per `000_overview.md` §11.9: gate requires both (mid + stress) to clear, or only stress? Recommendation: **both must clear Gate 4 (walk-forward 4/4)**, and the headline numbers reported are the stress numbers. The optimistic mid-fill numbers are reported alongside as an upper bound only.

### 3.2 Commissions and fees

Per `MASTER_LOG.md` decision 2 (IBKR via ib_async):

- **IBKR commission:** $0.65 per contract.
- **NYSE-arca / OCC fee:** $0.01 per contract.
- **Total per contract round-trip:** $1.32 (entry + exit).

For a debit vertical, this is per leg per side, so 4 contract-actions = $2.64 round-trip per spread.

### 3.3 SIG-style 50% EV haircut

Per `MASTER_LOG.md` critical rule 4 and `OptionsUltra` §18.7 gate 5: assume your edge is 50% of estimate, and the trade must still be positive EV. The engine computes:

```
EV_raw = P_win × W − P_loss × L − C
EV_haircut = (P_win × 0.5) × W − (1 − P_win × 0.5) × L − C
            (i.e., halve the win probability against base rate, recompute)
```

Wait — actually re-read the rule: "assume your edge is 50% of estimate." The literal interpretation is to halve the **edge** (P_win − P_break_even), not the win probability. Use:

```
P_break_even = (L + C) / (W + L)
edge = P_win − P_break_even
edge_haircut = 0.5 × edge
P_win_haircut = P_break_even + edge_haircut
EV_haircut = P_win_haircut × W − (1 − P_win_haircut) × L − C
```

This formulation is monotonic and mathematically clean. The trade must satisfy `EV_haircut > 0` to clear gate 2 of the 6 EV gates (`007_ev_gates.md` §2).

### 3.4 IV friction beyond spread

The 50% haircut is the framework's headline IV-friction reserve. In addition, the engine separately models:

- **Vega bleed.** For long-vega positions, an exogenous −1 IV-pt-per-week vol drift is applied to the position MTM under stress, to test exit timing sensitivity.
- **IV crush events.** Per `008_kill_conditions.md`, single-day IV moves > 5pp downward across > 50% of the book pause the sleeve. In backtest, the engine flags but does not pause, and the post-run report shows EV with and without those days.

## 4. Position sizing — eighth-Kelly with hard caps

Per `MASTER_LOG.md` critical rule 7 (eighth-Kelly first 100 trades) and rule 15 ($300 per-name hard cap).

### 4.1 Full-Kelly fraction

Standard Kelly for binary outcomes:

```
f_full = (P_win × W − P_loss × L) / (W × L)
```

where W is dollar gain on win, L is dollar loss on loss, both per unit of bankroll **at risk** in the trade. For long calls with the triple-barrier exits in §7, W = 0.6 × debit, L = 0.5 × debit (default; see §7).

### 4.2 Sizing tiers (locked)

Per `MASTER_LOG.md` critical rule 7:

| Tier | Fraction | Eligibility |
|---|---|---|
| Eighth-Kelly | 0.125 × f_full | Research / 0–100 trades |
| Quarter-Kelly | 0.25 × f_full | 100+ trades + Gate-pass |
| Half-Kelly | 0.5 × f_full | 250+ trades, Sharpe > 1.5 |
| Three-quarter-Kelly | 0.75 × f_full | 500+ trades, Sharpe > 2.0, DD < 15% |
| Full-Kelly | NEVER | n/a |

Sleeve A v1 backtest is run at **eighth-Kelly only**. The other tiers are reported in the result table for reference but are not the decision metric.

### 4.3 Hard caps (binding override)

Per `MASTER_LOG.md` critical rule 8 + 15. After Kelly suggests a dollar size:

```
size = min(
    kelly_size,
    300,                           # per-name hard cap (absolute $)
    0.05 × bankroll,               # per-name 5% cap (relative)
    1500,                          # per-sleeve 25% cap on $6K
    daily_remaining_2pct_budget,   # per-day 2% risk cap, computed live
    vega_budget_remaining,         # 1% bankroll per IV point vega
)
```

If `size < 1 contract` after rounding, the trade is refused with reason `size_below_minimum_one_contract` and a no-trade-ledger row is written.

### 4.4 Vega budget

Per `MASTER_LOG.md` critical rule 8: 1% bankroll per IV point vega = $60 of long vega per IV point on $6K.

For a candidate trade with vega `v` per contract:

```
contracts_max_by_vega = floor(60 / v) per IV-point — i.e., total long vega across the book ≤ 60.
remaining_vega_budget = 60 − sum(open_position_vega_per_iv_pt)
```

If remaining ≤ 0, the trade is refused with `vega_budget_exhausted`.

### 4.5 Per-day risk cap

Per `MASTER_LOG.md` critical rule 14 (daily auto-halt at −2% bankroll). At Sleeve A entry time, the engine checks:

```
daily_risk_used = sum(max-loss of all today's entries, real-time)
remaining_2pct = max(0, 120 − daily_risk_used)
if max_loss_of_this_trade > remaining_2pct: refuse with reason daily_2pct_exhausted
```

The daily auto-halt itself is the global Risk Agent's job; the sleeve-level rejection above is the soft local guard.

## 5. Entry logic — translating the ensemble vote into a trade

This is the precise rule by which the multi-lookback ensemble vote and the 4-of-6 confluence become a single tradeable event.

### 5.1 Trigger conditions (per (symbol, bar_close_ts))

Per `000_overview.md` §8, all 8 scan gates pass:

1. In OLU.
2. Not within 7 days of earnings.
3. Long-term regime up.
4. ATR sane.
5. EMA stack aligned and rising.
6. Multi-lookback trend agreement: `trend_ensemble_agree_count ≥ 4`.
7. TOS confluence: ≥ 4 of 6 indicator-state checks fire.
8. Entry confluence: pullback within 0.5×ATR of EMA21 OR breakout of 20-bar high on volume ≥ 1.3× 20-bar avg.

### 5.2 Confluence count and confidence

The TOS confluence score is `confluence_count ∈ {4, 5, 6}` (since ≥ 4 is required to fire). Higher score → higher confidence:

| confluence_count | confidence_band | Behavior |
|---|---|---|
| 6 | high | Eligible for normal sizing |
| 5 | medium | Eligible for normal sizing |
| 4 | low | Eligible **only if** entry trigger is pullback (not breakout). Breakouts at 4-of-6 are deferred to watch list. |

Rationale: breakouts at marginal confluence are the most likely false starts. Pullbacks with marginal confluence are buying-into-strength on a known-good name and are less risky to size on. This rule may be tuned by Optuna (`006_optuna_search_space.md`).

### 5.3 Trend-ensemble vote weighting

The five lookback trend scores are equal-weighted in the headline ensemble per `MASTER_LOG.md` rule 6 (the "ensemble" is by definition equal-weight unless walk-forward shows a different weighting beats equal-weight cleanly — see `004_walk_forward_design.md` §5).

A trade fires only when:
- `trend_ensemble_agree_count ≥ 4` (4 of 5 lookbacks have positive trend score), AND
- `trend_ensemble_signed = +1` is **not** required (we tolerate one disagreeing lookback in the ensemble), AND
- The shortest lookback (10) and the longest (252) **must both** agree positive. Rationale: requires both regime and momentum to align — a fast move without long-term confirmation is a swing-trade not a Sleeve-A trade, and a long-trend without recent momentum is a stale-name not a Sleeve-A trade.

The "shortest+longest required" rule is **not** in the original `sleeve_scan_designs.md` §3 spec. It is novel to this design doc; flagged for Charles approval. Justification for the rule comes from the asymmetric importance of the regime endpoints in time-series momentum literature (Moskowitz et al. 2012) — interior lookbacks are correlated, endpoints carry the most independent information.

### 5.4 Multi-candidate-per-day handling

If multiple symbols fire on the same bar_close_ts, candidates are ranked by:

1. Confluence count descending.
2. Trend ensemble score descending.
3. ATR / close ascending (less volatile names first; less likely to whipsaw the per-name hard cap).

The top N candidates are passed to the EV/sizing pipeline in rank order. N is implicitly bounded by the per-day 2% risk cap; once exhausted, remaining candidates write to the no-trade ledger with reason `daily_2pct_exhausted`.

### 5.5 Symbol cooldown

After an exit (any reason), the same symbol cannot re-enter for 5 trading days. This prevents the engine from relentlessly re-buying the same losing name. The 5-day cooldown is novel; justified by the average triple-barrier resolution time from the legacy 6,964-trade sample (~10 days mean), so 5 days = half-life.

## 6. Structure selection (long call vs debit vertical)

Per `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.4 and `OptionsUltra` §17.2 (long calls preferred at low IV).

### 6.1 Decision rules (deterministic)

```
if iv30_pct_252 < 30:
    structure = LONG_CALL_50D       # ATM 50Δ call
    dte_target = 60                  # 45-90 acceptable
elif iv30_pct_252 < 60:
    structure = DEBIT_VERTICAL_30_50 # 50Δ long, 30Δ short
    dte_target = 45                  # 30-60 acceptable
elif iv30_pct_252 < 80:
    structure = DEBIT_VERTICAL_30_50
    dte_target = 30                  # 30-45 acceptable
else:
    structure = SKIP                 # IV too rich for v1; calendar/diagonal in Phase 3
```

### 6.2 Strike selection details

- **LONG_CALL_50D:** pick the strike with delta closest to 0.50, breaking ties by tighter spread.
- **DEBIT_VERTICAL_30_50:** long leg = strike with delta closest to 0.50; short leg = strike with delta closest to 0.30; both same expiry; both must satisfy `is_quotable`.
- **DTE selection:** pick the listed expiry whose DTE is closest to `dte_target`. Standard monthly preferred over weeklies; weeklies allowed if no monthly within ±15 days of target.

### 6.3 Refusal cases

- No expiry within ±15 days of dte_target.
- Selected strike's `is_quotable == False`.
- Spread > 5% of mid on the long leg (separate from the wider 10% engine refusal in §3.1).
- For verticals: net debit ≤ 0 (chain inversion artifact) or > 0.7 × spread width (no juice).

All refusals write a no-trade-ledger row with reason.

## 7. Exit logic — triple-barrier

Per `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.5 (López de Prado triple-barrier) and `OptionsUltra` §17.6 (triple-barrier dominates ATR trails by 42% in legacy test set).

### 7.1 Triple barrier definition

For each entered trade:

| Barrier | Threshold | Action |
|---|---|---|
| Upper (profit target) | +60% of debit | Close at next bar mid (stress: 0.7-mark-to-mid) |
| Lower (stop) | −50% of debit | Close at next bar mid |
| Time | 30 calendar days for daily-stack entries; 60 calendar days for weekly-stack entries (DTE > 60 at entry) | Close at next bar mid |

Whichever hits first wins. If two hit on the same bar, lower hits first (conservative tie-break — penalizes the engine).

### 7.2 Stack-level vs daily-level

The 30-day vs 60-day time barrier choice is determined by entry DTE:

- `entry_dte ≤ 60` → daily-stack entry, 30-day time barrier.
- `entry_dte > 60` → weekly-stack entry, 60-day time barrier.

Per `OptionsUltra` §17.2: weekly stack requires 90+ DTE, daily stack 30–45 DTE. Our DTE selection (§6.1) hits 30, 45, or 60 depending on IV — so most trades will be daily-stack with 30-day time barriers.

### 7.3 Open question

Original Sleeve Research Plan §1.1.5 used +40%/−50%; OptionsUltra §18.4 used +60%/−50% in the worked NVDA example. We've taken +60%/−50% as default. **Confirm with Charles.** Both can be evaluated in the Optuna search space (`006_optuna_search_space.md`) and walk-forward result.

### 7.4 No mid-trade re-evaluation of the entry signal

Once entered, the engine does **not** exit because the entry signal degraded. The triple-barrier is the only exit. Reason: re-evaluating the signal mid-trade is a feedback loop that overfits to the test set and erases the test of the entry signal's edge. If the signal regime breaks at the universe level (`008_kill_conditions.md` §3 indicator-stack regime break), the sleeve pauses for new entries but existing positions ride to their barriers.

### 7.5 Discretionary close (live only)

Live mode allows a discretionary close override. In backtest, this is a no-op. In live, the override writes to the no-trade ledger as `manual_close_override` and the EV-of-overrides quarterly review (`OptionsR_Rebuild_Master_Plan_v2.md` §4.4) tracks whether discretionary closes added or destroyed value.

## 8. Trade row schema

Each completed trade writes one row to `experiments/sleeve_a/results/{run_id}/trades.parquet`:

| Column | Type | Description |
|---|---|---|
| `trade_id` | str | UUID |
| `symbol` | str |  |
| `entry_ts`, `exit_ts` | timestamp |  |
| `entry_dte`, `exit_dte` | int |  |
| `entry_structure` | enum |  |
| `entry_debit`, `exit_credit` | float | $ per spread/contract |
| `contracts` | int |  |
| `entry_iv30_pct` | float |  |
| `exit_reason` | enum {UPPER, LOWER, TIME, REGIME_BREAK, SLEEVE_PAUSED} |  |
| `pnl_dollars` | float | net of commissions and fees |
| `pnl_pct_debit` | float |  |
| `confluence_count` | int |  |
| `trend_ensemble_score` | float |  |
| `confidence_band` | enum |  |
| `kelly_full` | float |  |
| `kelly_used` | float | always 0.125 in v1 |
| `cap_binding` | enum {KELLY, PER_NAME_300, PER_NAME_5PCT, SLEEVE_25PCT, DAILY_2PCT, VEGA, NONE} |  |
| `gate_results` | json | per-gate pass/fail snapshot at entry |
| `slippage_dollars` | float |  |
| `commission_dollars` | float |  |
| `ev_raw_at_entry` | float |  |
| `ev_haircut_at_entry` | float |  |

This row is the unit of analysis for all downstream metrics (CPCV, walk-forward folds, DSR, PBO, kill-condition validation).

## 9. No-trade ledger

Identical schema except `pnl_dollars = 0`, `exit_reason = NA`, and a `refusal_reason` column with one of:

`scan_gate_failed`, `chain_unavailable`, `no_quotable_strike`, `ev_raw_negative`, `ev_haircut_negative`, `two_sided_quote_fail`, `iv_vega_cap_exceeded`, `spread_too_wide`, `time_window_closed`, `size_below_minimum_one_contract`, `vega_budget_exhausted`, `daily_2pct_exhausted`, `sleeve_paused`, `regime_off`.

Per `OptionsR_Rebuild_Master_Plan_v2.md` Gate 7, the no-trade ledger must be operational during the paper period (Phase 2 deliverable).

## 10. Backtest determinism and reproducibility

- Random seed for any randomized step (e.g., the random-entry baseline) is logged in run metadata. The default seed is `0xC0FFEE`.
- Every output file carries a `run_id` (UUID), `git_sha` (commit at run time), `code_hash` (sha256 of all source files imported), and `data_hash` (sha256 of the input parquet files).
- Re-running with the same `git_sha` and `data_hash` must produce identical trade rows. CI test verifies on a tiny universe (3 symbols, 1 year).

## 11. Performance targets (engineering, not edge)

- Full 6-year, 101-symbol backtest: < 15 minutes wall-clock on a workstation laptop. Justification: walk-forward 20 folds × Optuna 200 trials = 4,000 backtest invocations. At 15min each that is 1,000 hours; need to parallelize at least 16-way to fit in ~3 days.
- Memory: < 16 GB peak. Avoids cloud-only dev loop.
- The vectorized layer should produce all candidates for the full backtest in < 60 seconds; the per-event loop is the hot path and must be JIT-compiled (numba) where it dominates profile.

These are engineering acceptance criteria for `libs/optionsr_bt/`, not research findings.

## 12. Open questions Charles must close

1. **Stress fill threshold.** 0.7 mark-to-mid is the default. Confirm or adjust to 0.5.
2. **Triple-barrier ratios.** +60%/−50% (this doc) vs +40%/−50% (`Sleeve_Research_Plan_v1.md` §1.1.5). Recommendation: include both as Optuna candidates; walk-forward picks.
3. **Time barrier.** 30 days daily-stack, 60 days weekly-stack. Confirm.
4. **Shortest+longest lookback rule (§5.3).** Novel to this doc. Approve or strike.
5. **5-day symbol cooldown (§5.5).** Novel to this doc. Approve or adjust.
6. **Confluence-band breakout-vs-pullback gating (§5.2).** Novel to this doc. Approve or remove.
7. **Daily-stack vs weekly-stack DTE cutoff at 60.** Could also be 45. Confirm.
8. **Both mid AND stress passing Gate 4.** Default is yes. Confirm.
9. **Calendar/diagonal in v1 for IV>80?** Default is `SKIP`. Phase 3 adds those structures. Confirm.
