# Sleeve A — Kill Conditions

**Phase:** 1 (Research, planning only)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `optionsr_logs/MASTER_LOG.md` critical rules 13 (kill switch), 14 (daily auto-halt), 16 (live shadow)
- `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.7 (legacy kill criteria)
- `OptionsR_Rebuild_Master_Plan_v2.md` §11.3 (risk + growth kill criteria)
- `experiments/sleeve_a/007_ev_gates.md` — gates that, if too many trip, indicate sleeve degradation
- `experiments/sleeve_a/010_first_week_throttle.md` — operational kill triggers in week 1

---

## 1. Hierarchy

There are three levels of kill that act on Sleeve A:

1. **Global daily auto-halt** (`MASTER_LOG.md` rule 14): Risk Agent auto-disables all sleeves if daily P&L hits −2% ($120 on $6K). This is unconditional and cannot be relaxed by sleeve-level state. Phase 0 deliverable.
2. **Manual kill switch** (`MASTER_LOG.md` rule 13): single command + cockpit button — flat-closes all positions, disables all sleeves immediately. Operates above the per-sleeve kill conditions.
3. **Sleeve-level kill conditions** (this doc): pause Sleeve A specifically. Other sleeves continue if running. Triggered by sleeve-specific signal degradation.

This doc covers level 3. Levels 1 and 2 are platform-wide and not Sleeve-A-specific.

A sleeve "pause" means: no new entries; existing positions ride to their triple-barrier exits. A sleeve "kill" means: no new entries AND existing positions are flat-closed at the next bar mid (stress: 0.7-mark-to-mid). The conditions below are pauses unless explicitly stated as kills.

## 2. Sleeve-level pause conditions

### 2.1 Regime mismatch (most common in production)

**Condition:** Regime Agent classifies macro state as `RISK_OFF`, defined as either:
- HMM regime classifier output state == "bear", OR
- (`spx_50d_below_200d == True`) AND (`vix_above_30_5d == True`).

**Action:** Pause Sleeve A new entries. Re-enable when regime returns to `NEUTRAL` or `RISK_ON` for **2 consecutive trading days**.

**Justification:** Sleeve A is a long-trend strategy; running it in a risk-off regime is the highest-EV way to lose money quickly. The legacy plan (`OptionsR_Sleeve_Research_Plan_v1.md` §1.1.7) explicitly lists "SPX 50d < 200d AND VIX > 30 sustained — reduce to eighth-Kelly until re-validated." The improvement here is to pause entries entirely (we are already at eighth-Kelly in v1), not just downgrade further.

**Validation during walk-forward:** the walk-forward report (per `004_walk_forward_design.md` §8) tags each fold with its modal regime state. Folds that are predominantly `RISK_OFF` show what would happen if the pause logic was off — they should be the worst-performing folds. If they aren't, the regime classifier is mis-firing and needs tuning before live.

### 2.2 Indicator-stack regime break (universe-level)

**Condition:** Across the OLU universe, `% of names in EMA-stack-aligned-long state` drops below **15%** for 5+ trading days.

**Action:** Pause Sleeve A new entries. Re-enable when % aligned ≥ 25% for 2 consecutive trading days.

**Justification:** The Sleeve A signal is the EMA stack. If the universe-wide breadth of stack-alignment collapses, the signal itself is in regime-shift territory. A 15% threshold is novel to this design; a baseline reading on the OLU would be 30-50% in trending markets, 20-30% in chop, 10-20% in correction. 15% as the floor is calibrated to "this is a correction, not a trend regime." The 25% re-enable threshold leaves a buffer above 15% to avoid flapping.

**Validation during walk-forward:** the engine logs the daily breadth metric. The Phase 2 fold report shows breadth time series with the 15% floor plotted; we verify the threshold actually fires during 2022 H1 and Aug-2024, and does **not** fire in normal chop.

### 2.3 Consecutive losses

**Condition:** **5 consecutive Sleeve-A trades close as losers** (lower-barrier or time-barrier with negative PnL).

**Action:** Pause Sleeve A new entries for 2 trading days; on resumption, only the highest-confluence (count = 6) trades are eligible until the next winner closes.

**Justification:** This threshold is **novel** and requires walk-forward validation. The reasoning:

- Sleeve A's legacy hit rate is 57.9% (`OptionsUltra` §17.2). Under independence, the probability of 5 consecutive losers from a Bernoulli(0.421-loss) distribution is `0.421^5 ≈ 1.3%` per starting trade. Run that across N trades, the probability of seeing at least one streak of 5 losses in a 100-trade window is approximately `1 − (1 − 0.013)^96 ≈ 71%`. So 5-streaks happen often by chance.
- However, **5+ streaks** (i.e., streak length ≥ 6) under independence are at `0.421^6 ≈ 0.55%` per starting trade — substantially rarer. Seeing a 5-streak is consistent with chance; seeing a 6-streak is more likely a regime shift.
- Sleeve A's typical trade arrival rate is ~0.5 entries per day per active sleeve (intuited from legacy data). 5 consecutive losses span ~10 trading days. That is a meaningful window where conditions have changed.

So **5** is the threshold at which we pause and reassess. The pause is short (2 days) and the re-entry is high-confluence-only — the strategy is "back off, validate, then resume cautiously," not "kill and rebuild."

The threshold is the **5th percentile of historical loss-streak length** in the legacy 6,964-trade sample. To be validated during walk-forward by computing the empirical distribution of streak lengths in the 4 feature folds. If the 99th percentile of streak length is observed to be 6 or 7 (not 5), the threshold is updated upward before live cutover. The conservative starting point is 5 because false-pause is cheap (2 days lost) and false-continue is expensive (further losses).

**Data point used to validate during walk-forward:** the `oos_n_trades` and trade-level PnL series per fold. Compute streak-length CDF; verify 5 is the 95th–99th percentile threshold. Update if not.

### 2.4 Drawdown threshold

**Condition:** Sleeve A drawdown exceeds **15% from sleeve peak equity**.

Sleeve equity = sum of closed-trade PnL + open-position MTM. Sleeve peak = maximum sleeve equity since cutover. Drawdown = (sleeve_equity − sleeve_peak) / sleeve_peak.

**Action:** Pause Sleeve A new entries. Existing positions continue to triple-barrier. Re-enable when **rolling 63-day Sharpe > 0** (sleeve has recovered to neutral) AND drawdown is < 7% from peak.

**Justification:** Per `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.9, expected backtest max DD is 15-25% with realistic widening to 20-35% in adverse regimes. A 15% threshold is the **lower bound** of the expected range — meaning the kill fires before drawdown gets to "normal worst case." This is intentionally conservative for v1 because:
1. The eighth-Kelly sizing is deliberately undersized; a 15% drawdown on a sleeve sized for 30%+ growth is a meaningful underperformance signal.
2. We have no live performance data; a conservative kill is the safety belt.
3. Re-enabling is conditional on rolling 63d Sharpe > 0, which gives the strategy time to demonstrate it has recovered — not just had one good trade.

**Validation during walk-forward:** the `oos_max_dd` per fold is reported. The fraction of folds with peak DD > 15% under the kill-active simulation should be close to the fraction without kill, except for folds where the kill fires and prevents a deeper drawdown. We want the kill to demonstrate clear value in 2022-style folds (paused before DD compounded) and minimal damage in 2024-style folds (didn't pause unnecessarily).

### 2.5 IV crush event

**Condition:** Single-trading-day move in 30d IV > **5 percentile points** downward across **> 50% of open Sleeve-A positions**.

**Action:** Pause Sleeve A new entries until **1 full trading day of stable IV** (no position experiences a > 2 pp 30d-IV move).

**Justification:** Sleeve A is long vega via long calls. IV crushes happen on:
- Earnings releases (largely excluded by the 7-day filter, but a missed-earnings event slips through).
- Macro shock resolutions (FOMC announcements where IV had been bid up pre-event).
- VIX spike-and-collapse cycles.

A 5-pp drop across half the book is not a Sleeve A failure — it is an environmental event that has already happened by the time it's detected. Pausing prevents adding to a now-cheaper-vol regime where the existing positions have already absorbed the hit.

**Re-enable after 1 day stable** is short because IV crushes are usually one-off; 24 hours is enough to confirm not multi-day.

**Validation during walk-forward:** the engine should produce a small number of these events per year (~5–10 across the 6-year window). If walk-forward reveals more, the threshold may be too tight and is creating false pauses.

### 2.6 EV haircut decay

**Condition:** Trailing-50-trade post-haircut EV mean ≤ 0.

**Action:** Pause Sleeve A new entries. Trigger a re-fit of the win-rate base-rate table (`007_ev_gates.md` §2.2) against the most recent 50 trades. Re-enable only after the re-fit produces a parameter set that, applied to the most recent 50 trades, would have produced positive haircut-EV.

**Justification:** This is the "the priors are out of date" detection. The base-rate table is fitted on the training fold and frozen for OOS. In production, the priors decay as the market regime shifts. A trailing-50-trade haircut-EV that has gone neutral or negative is the signal that the priors no longer match reality — not that the underlying signal is dead, but that the **edge estimate** is wrong.

**The re-fit is not a re-tune.** It is an update of the win-rate base-rate table to the recent regime. Optuna parameter set is unchanged. This is the only place in v1 production where any model parameter is touched without going through full walk-forward, and it is allowed because the parameter being touched (the win-rate prior) is structurally a measurement, not a tuning knob.

**Validation during walk-forward:** in Phase 2, simulate the trailing-50 EV decay across each fold; verify it correctly fires before drawdown compounds in the bad folds and does not fire in healthy folds.

## 3. Sleeve-level kill (full close-out, not pause) conditions

These are stricter than pauses — they flat-close existing Sleeve A positions and disable the sleeve until manual re-enable. There are three:

### 3.1 Catastrophic drawdown

**Condition:** Sleeve A drawdown > **25%** from sleeve peak equity.

**Action:** Flat-close all Sleeve A positions at next bar mid (stress: 0.7-mark-to-mid). Disable Sleeve A. Manual re-enable required, gated on a **fresh walk-forward run** with the new data appended.

**Justification:** 25% is the upper bound of the expected backtest DD range (`Sleeve_Research_Plan_v1.md` §1.1.9). Hitting it means the live behavior is at the worst end of the simulated distribution AND the pause condition (15% DD, §2.4) was insufficient to stop the bleed. At that point the priors and parameters need a full re-validation, not a re-fit.

### 3.2 Manual review escalation (week 1 only)

Per `010_first_week_throttle.md`, during the first 5 trading days post-cutover Charles reviews every Sleeve A trade end-of-session. If the review identifies any of:

- A trade that was logically wrong (e.g., obvious data bug masked as a signal),
- Two consecutive sessions with > 1% bankroll loss attributed to Sleeve A,
- Any IBKR fill that diverged from modeled fill by > 25%,

the cockpit kill button is pressed manually.

### 3.3 Indicator parity gate failure mid-flight

If at any point during live operation the parity gate (`MASTER_LOG.md` 2026-04-30 22:50 entry, `libs/optionsr_safety/parity_gate.py`) reports a parity drop below 0.99 for any of the 7 indicators, **all sleeves halt** including Sleeve A — this is a platform-wide kill, not sleeve-specific. Logged here as a reminder.

## 4. Re-enable protocol

The pause / kill conditions above all end with "re-enable" criteria. The re-enable always requires:

1. The triggering condition has cleared per its specific re-enable rule (regime back to neutral 2 days, breadth ≥ 25% 2 days, etc.).
2. The Risk Agent re-runs the 6 EV gates on the next valid candidate and confirms they pass.
3. **For sleeve kill (§3) only**: a fresh walk-forward run on data through the kill date is appended to the OOS record, and the Sharpe of the just-finished folds is positive.

For pauses, conditions 1 and 2 are sufficient. For kills, condition 3 is required.

**Manual override.** Charles can manually re-enable a paused sleeve via the cockpit. The override writes a no-trade-ledger row tagged `manual_pause_override` and the EV-of-overrides quarterly review (`OptionsR_Rebuild_Master_Plan_v2.md` §4.4) tracks whether overrides added or destroyed value. Manual override of a kill is **not** allowed without a fresh walk-forward — that is a hard rule, not a soft preference.

## 5. Interaction with the global daily auto-halt

If Sleeve A's behavior contributes to a day's −2% bankroll loss, the global auto-halt (`MASTER_LOG.md` rule 14) fires first. That disables **all** sleeves, not just Sleeve A. Re-enabling all sleeves is manual the next morning.

The sleeve-level conditions in §2 still update their state during a global auto-halt — e.g., consecutive-loss counter increments — so when the global auto-halt is cleared, the sleeve-level state is current.

## 6. Logging and observability

Every kill/pause action writes a row to `experiments/sleeve_a/results/{run_id}/sleeve_state_log.parquet`:

| Column | Description |
|---|---|
| `ts` | timestamp |
| `from_state` | enum {ACTIVE, PAUSED, KILLED} |
| `to_state` | enum {ACTIVE, PAUSED, KILLED} |
| `trigger` | enum {REGIME_OFF, BREADTH_BREAK, CONSECUTIVE_LOSSES, DRAWDOWN_15, IV_CRUSH, EV_HAIRCUT_DECAY, DD_25_KILL, MANUAL_REVIEW, MANUAL_OVERRIDE, GLOBAL_HALT} |
| `metric_value` | float — e.g., DD%, breadth%, streak length |
| `note` | str — free-form |

This log is the source of truth for the sleeve-state timeline shown in the cockpit and the research-lab.

## 7. Calibration roadmap (post-walk-forward)

The numeric thresholds in this doc are **starting values**. Walk-forward and CPCV produce empirical distributions for each:

| Threshold | Validate by |
|---|---|
| Breadth 15% / 25% (§2.2) | Histogram of daily breadth across 6-year history; pick the floor that fires in 2022 H1 and Aug-2024 only |
| Consecutive losses 5 (§2.3) | Streak-length CDF from per-fold trades; pick 99th percentile + 0 buffer |
| Drawdown 15% pause / 25% kill (§2.4, §3.1) | Per-fold max DD distribution; pause threshold = 80th pct, kill = 99th pct |
| IV crush 5pp / 50% of book (§2.5) | Per-fold IV-move histogram; threshold = 95th percentile of single-day IV moves |
| EV decay trailing 50 (§2.6) | Per-fold rolling-50 EV time series; threshold = visit-zero rate < 5% in healthy folds |

These calibrations happen in Phase 2 after the walk-forward run produces fold-level data. The thresholds in this doc are pre-calibration; they will be revised before live cutover in `008_kill_conditions.md` v2.

## 8. State machine summary

Sleeve A's runtime state machine has four states: `ACTIVE`, `PAUSED`, `KILLED`, and `RESEARCH_ONLY` (drawdown 15% downgrade per §2.4 — manage existing only, no new entries). Transitions:

```
             ┌──────────── ACTIVE ────────────┐
             │        │        │        │           │
             v        v        v        v           v
         REGIME    BREADTH  CONSEC   IV_CRUSH    EV_DECAY
          OFF      BREAK    LOSSES
             │        │        │        │           │
             └──────── PAUSED ───────────────┘
                       │
              re-enable conditions met (§4)
                       │
                       v
                    ACTIVE

From ACTIVE: drawdown > 15% → RESEARCH_ONLY (no new entries; ride existing)
             drawdown > 25% → KILLED (flat-close all)
             manual review escalation → KILLED
From RESEARCH_ONLY: rolling 63d Sharpe > 0 AND DD < 7% → ACTIVE
From KILLED: fresh walk-forward fold passes → ACTIVE (manual restart only)
```

The Risk Agent is the state owner. The cockpit shows the current state on every Sleeve A trade card.

## 9. Open questions Charles must close

1. **Consecutive-loss kill threshold = 5.** Justified above; validate in walk-forward, may shift to 6 or 7. Confirm starting at 5.
2. **Breadth threshold 15% (pause) / 25% (re-enable).** Confirm or adjust.
3. **Drawdown thresholds 15% (pause) / 25% (kill).** Confirm or adjust.
4. **IV-crush definition** (5pp / day / 50% of book). Confirm.
5. **EV-haircut-decay window length 50 trades.** Confirm or shorten to 30.
6. **Sleeve kill flat-close at next bar mid** (vs LMT-favorable). Default flat-close. Confirm.
7. **Manual override authority for pauses** (yes), for kills (no without fresh WF). Confirm.
