# OptionsR — Locked Constants Registry

**Date:** 2026-05-02
**Authoritative source for the Hypothesis Agent allowlist.**
**Mutability rule:** any constant marked `IMMUTABLE` is frozen against the synthetic-kernel sweep verdicts and cannot be perturbed by the Hypothesis Agent without a Charles-signed amendment to this document. Constants marked `MUTABLE` are within the Hypothesis Agent's allowed perturbation surface.

All values lifted from the per-sleeve research reports and the master log. Each row's `source_PR` is the PR that first set the value on a research branch.

---

## 1. Sleeve A — Trend Continuation Long (validated, legacy)

| sleeve_id | constant_name | value | gate_floor / dimension | mutability | source_PR |
|-----------|---------------|-------|------------------------|------------|-----------|
| A | LOOKBACKS | `[20, 60, 120, 252]` | ensemble dimension | IMMUTABLE | PR 1 |
| A | ENSEMBLE_AGREEMENT_THRESHOLD | 0.75 | min agreement (3-of-4) | IMMUTABLE | PR 1 |
| A | TIME_STOP_DAILY_DTE | 30 | exit horizon | MUTABLE | PR 1 |
| A | TIME_STOP_WEEKLY_DTE | 60 | exit horizon | MUTABLE | PR 1 |
| A | UPPER_BARRIER_PCT | 0.40 | profit target | MUTABLE | PR 1 |
| A | SIZING_TIER_INITIAL | quarter-Kelly | sizing | IMMUTABLE | PR 1 |
| A | SIZING_TIER_GRADUATION_TRADES | 100 | trade count | IMMUTABLE | PR 1 |
| A | SIZING_TIER_GRADUATION_SHARPE | 0.80 | min Sharpe | IMMUTABLE | PR 1 |
| A | SIZING_TIER_GRADUATION_MAXDD | 0.20 | DD ceiling | IMMUTABLE | PR 1 |
| A | PER_NAME_HARD_CAP_USD | 150 | per-name cap | IMMUTABLE | PR 1 |
| A | PER_DAY_RISK_CAP_PCT | 0.02 | bankroll | IMMUTABLE | PR 1 |
| A | SLEEVE_CAP_PCT | 0.25 | bankroll | IMMUTABLE | PR 1 |

---

## 2. Sleeve A2 — Trend-Pullback Long (skeleton; fail-closed on synthetic)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| A2 | SLEEVE_A2_SHARPE_FLOOR | 1.00 | Sharpe | IMMUTABLE | PR 9 |
| A2 | SLEEVE_A2_MAX_DD_CEILING | 0.15 | MaxDD | IMMUTABLE | PR 9 |
| A2 | SLEEVE_A2_MIN_TRADES | 150 | sample | IMMUTABLE | PR 9 |
| A2 | SLEEVE_A2_HIT_RATE_FLOOR | 0.45 | hit | IMMUTABLE | PR 9 |
| A2 | SLEEVE_A2_PROFIT_FACTOR_FLOOR | 1.40 | PF | IMMUTABLE | PR 9 |
| A2 | SLEEVE_A2_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 9 |
| A2 | SLEEVE_A2_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 9 |
| A2 | SLEEVE_A2_EV_FLOOR | 0.00 | EV | IMMUTABLE | PR 9 |
| A2 | NOTIONAL_RISK_CAP | 0.015 | sizing | IMMUTABLE | PR 9 |
| A2 | SPREAD_HAIRCUT_BPS | 25.0 | friction | MUTABLE | PR 9 |
| A2 | THETA_BLEED_BPS_PER_DAY | 8.0 | friction | MUTABLE | PR 9 |
| A2 | KELLY_CEILING | 0.25 | sizing | IMMUTABLE | PR 9 |

---

## 3. Sleeve B1 — Dip-Buy Uptrend (scanner-only; fail-closed)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| B1 | SLEEVE_B1_HIT_RATE_FLOOR | 0.55 | hit | IMMUTABLE | PR 5 |
| B1 | SLEEVE_B1_PROFIT_FACTOR_FLOOR | 1.40 | PF | IMMUTABLE | PR 5 |
| B1 | SLEEVE_B1_SHARPE_FLOOR | 1.00 | Sharpe | IMMUTABLE | PR 5 |
| B1 | SLEEVE_B1_MAX_DD_CEILING | 0.15 | MaxDD | IMMUTABLE | PR 5 |
| B1 | SLEEVE_B1_MIN_TRADES | 200 | sample | IMMUTABLE | PR 5 |
| B1 | SLEEVE_B1_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 5 |
| B1 | SLEEVE_B1_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 5 |
| B1 | NOTIONAL_RISK_CAP | 0.015 | sizing | IMMUTABLE | PR 5 |

---

## 4. Sleeve B3 — Capitulation Long (scanner; HOLD on lock)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| B3 | LOOKBACKS | `[10, 20, 40, 60, 120]` | ensemble | IMMUTABLE | PR 4 |
| B3 | IV_RANK_CEILING | 0.85 | regime gate | IMMUTABLE | PR 4 |
| B3 | SECTOR_BREADTH_FLOOR | 0.50 | regime gate | IMMUTABLE | PR 4 |
| B3 | THRESHOLD | 12.0 | entry score | IMMUTABLE | PR 4 |
| B3 | UPPER_BARRIER_PCT | 0.50 | exit | IMMUTABLE | PR 4 |
| B3 | LOWER_BARRIER_PCT | -0.40 | exit | IMMUTABLE | PR 4 |
| B3 | TIME_BARRIER_DTE | 21 | exit | IMMUTABLE | PR 4 |
| B3 | SIGNAL_DECAY_THRESHOLD | 10 | exit | IMMUTABLE | PR 4 |
| B3 | SIGNAL_DECAY_BARS | 2 | exit | IMMUTABLE | PR 4 |
| B3 | SIZING_TIER | quarter-Kelly | sizing | IMMUTABLE | PR 4 |
| B3 | VOL_TARGET_DAILY_NLV | 0.0030 | sizing | IMMUTABLE | PR 4 |
| B3 | SLEEVE_CAP_AT_6K_PCT | 0.15 | sizing | IMMUTABLE | PR 4 |
| B3 | SLEEVE_B3_HIT_RATE_FLOOR | 0.55 | hit (validation tier) | IMMUTABLE | PR 4 |
| B3 | SLEEVE_B3_PROFIT_FACTOR_FLOOR | 1.50 | PF (validation tier) | IMMUTABLE | PR 4 |
| B3 | SLEEVE_B3_SHARPE_FLOOR | 1.20 | Sharpe (validation tier) | IMMUTABLE | PR 4 |
| B3 | SLEEVE_B3_MAX_DD_CEILING | 0.12 | MaxDD (validation tier) | IMMUTABLE | PR 4 |
| B3 | SLEEVE_B3_MIN_TRADES_PER_FOLD | 100 | sample | IMMUTABLE | PR 4 |

---

## 5. Sleeve B4 — Breakout-Continuation Long (skeleton; fail-closed)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| B4 | SLEEVE_B4_HIT_RATE_FLOOR | 0.45 | hit | IMMUTABLE | PR 8 |
| B4 | SLEEVE_B4_PROFIT_FACTOR_FLOOR | 1.40 | PF | IMMUTABLE | PR 8 |
| B4 | SLEEVE_B4_SHARPE_FLOOR | 1.00 | Sharpe | IMMUTABLE | PR 8 |
| B4 | SLEEVE_B4_MAX_DD_CEILING | 0.15 | MaxDD | IMMUTABLE | PR 8 |
| B4 | SLEEVE_B4_MIN_TRADES | 150 | sample | IMMUTABLE | PR 8 |
| B4 | SLEEVE_B4_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 8 |
| B4 | SLEEVE_B4_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 8 |
| B4 | QUARTER_KELLY_NOTIONAL_CAP | 0.020 | sizing | IMMUTABLE | PR 8 |
| B4 | PER_NAME_HARD_CAP_USD | 300.0 | per-name cap | IMMUTABLE | PR 8 |
| B4 | DEFAULT_BID_ASK_HALF_SPREAD_BPS | 35.0 | friction | MUTABLE | PR 8 |
| B4 | DEFAULT_COMMISSION_PER_CONTRACT_USD | 0.65 | friction | MUTABLE | PR 8 |
| B4 | TARGET_GRID_SIZE | 250 | research | IMMUTABLE | PR 8 |
| B4 | DEFAULT_UNIVERSE_SIZE | 30 | research | IMMUTABLE | PR 8 |

---

## 6. Sleeve D — Premium Collection (§2.7 short-prem carve-out, 18% DD)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| D | **SLEEVE_D_MAX_DD_CEILING** | **0.18** | MaxDD (§2.7 carve-out) | IMMUTABLE | PR 6 |
| D | NOTIONAL_RISK_CAP | 0.015 | sizing | IMMUTABLE | PR 6 |
| D | ASSIGNMENT_RISK_BPS | 12.0 | friction | IMMUTABLE | PR 6 |
| D | MIN_UNIVERSE_SIZE | 25 | data | IMMUTABLE | PR 6 |
| D | SLEEVE_D_HIT_RATE_FLOOR | 0.55 | hit | IMMUTABLE | PR 6 |
| D | SLEEVE_D_PROFIT_FACTOR_FLOOR | 1.20 | PF (premium-seller relaxed) | IMMUTABLE | PR 6 |
| D | SLEEVE_D_SHARPE_FLOOR | 1.00 | Sharpe | IMMUTABLE | PR 6 |
| D | SLEEVE_D_MIN_TRADES_FLOOR | 100 | sample | IMMUTABLE | PR 6 |
| D | SLEEVE_D_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 6 |
| D | SLEEVE_D_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 6 |
| D | SLEEVE_D_EV_FLOOR | 0.00 | EV | IMMUTABLE | PR 6 |

---

## 7. Sleeve I39 — Income 3-9 DTE Short Premium (§2.7 carve-out, 18% DD)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| I39 | **SLEEVE_I39_MAX_DD_CEILING** | **0.18** | MaxDD (§2.7 carve-out) | IMMUTABLE | PR 11 |
| I39 | NOTIONAL_RISK_CAP | 0.015 | sizing | IMMUTABLE | PR 11 |
| I39 | ASSIGNMENT_RISK_BPS | 15.0 | friction | IMMUTABLE | PR 11 |
| I39 | MIN_UNIVERSE_SIZE | 20 | data | IMMUTABLE | PR 11 |
| I39 | EARNINGS_EXCLUSION_DAYS | 2 | data | IMMUTABLE | PR 11 |
| I39 | SLEEVE_I39_HIT_RATE_FLOOR | 0.55 | hit | IMMUTABLE | PR 11 |
| I39 | SLEEVE_I39_PROFIT_FACTOR_FLOOR | 1.30 | PF | IMMUTABLE | PR 11 |
| I39 | SLEEVE_I39_MIN_TRADES_FLOOR | 150 | sample | IMMUTABLE | PR 11 |
| I39 | SLEEVE_I39_SHARPE_FLOOR | 1.00 | Sharpe | IMMUTABLE | PR 11 |
| I39 | SLEEVE_I39_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 11 |
| I39 | SLEEVE_I39_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 11 |
| I39 | SLEEVE_I39_EV_FLOOR | 0.00 | EV | IMMUTABLE | PR 11 |

---

## 8. Sleeve I78 — Income 7-8 DTE Weekly Short Premium (§2.7 carve-out, 18% DD)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| I78 | **SLEEVE_I78_MAX_DD_CEILING** | **0.18** | MaxDD (§2.7 carve-out) | IMMUTABLE | PR 10 |
| I78 | NOTIONAL_RISK_CAP | 0.015 | sizing | IMMUTABLE | PR 10 |
| I78 | ASSIGNMENT_RISK_BPS | 13.0 | friction | IMMUTABLE | PR 10 |
| I78 | WEEKEND_GAP_BPS | 4.0 | friction | IMMUTABLE | PR 10 |
| I78 | MIN_UNIVERSE_SIZE | 20 | data | IMMUTABLE | PR 10 |
| I78 | EARNINGS_EXCLUSION_DAYS | 2 | data | IMMUTABLE | PR 10 |
| I78 | DTE_MIN | 7 | data | IMMUTABLE | PR 10 |
| I78 | DTE_MAX | 8 | data | IMMUTABLE | PR 10 |
| I78 | SLEEVE_I78_HIT_RATE_FLOOR | 0.50 | hit | IMMUTABLE | PR 10 |
| I78 | SLEEVE_I78_PROFIT_FACTOR_FLOOR | 1.20 | PF | IMMUTABLE | PR 10 |
| I78 | SLEEVE_I78_MIN_TRADES_FLOOR | 150 | sample | IMMUTABLE | PR 10 |
| I78 | SLEEVE_I78_SHARPE_FLOOR | 1.00 | Sharpe | IMMUTABLE | PR 10 |
| I78 | SLEEVE_I78_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 10 |
| I78 | SLEEVE_I78_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 10 |
| I78 | SLEEVE_I78_EV_FLOOR | 0.00 | EV | IMMUTABLE | PR 10 |

---

## 9. Sleeve M — Macro Tail Hedge (§2.7 gate substitution)

Standard 8-gate filter is structurally unfit for an insurance leg that runs negative-EV in calm regimes. The EV gate is **replaced** with `TailHedgeEffectiveness`; Sharpe and MaxDD ceilings are **N/A** for this sleeve.

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| M | OTM_BAND_FLOOR | 0.10 | strike-distance | IMMUTABLE | PR 13 |
| M | OTM_BAND_CEILING | 0.30 | strike-distance | IMMUTABLE | PR 13 |
| M | SLEEVE_M_ANNUAL_COST_CAP | 0.015 | annualised cost / NAV | IMMUTABLE | PR 13 |
| M | TAIL_DECILE_HIT_FLOOR | 0.70 | tail hit-rate (TailHedgeEffectiveness) | IMMUTABLE | PR 13 |
| M | MIN_TAIL_SAMPLES | 80 | sample (relaxed) | IMMUTABLE | PR 13 |
| M | TAIL_DECILE_PCT | 0.10 | tail-decile width | IMMUTABLE | PR 13 |
| M | TAIL_PROFIT_FACTOR_FLOOR | 1.0 | PF (TailHedgeEffectiveness) | IMMUTABLE | PR 13 |
| M | REGIME_INVERSION_THRESHOLD | 1.0 | regime detector | IMMUTABLE | PR 13 |
| M | CREDIT_SPREAD_BREACH_BPS | 50.0 | regime detector | MUTABLE | PR 13 |
| M | REALISED_VOL_ZSCORE_BREACH | 1.5 | regime detector | MUTABLE | PR 13 |
| M | KERNEL_VERSION | "0.0.1-synthetic" | provenance | IMMUTABLE | PR 13 |
| M | SLEEVE_M_HIT_RATE_FLOOR (relaxed) | 0.10 | hit (relaxed: most tail bets expire worthless) | IMMUTABLE | PR 13 |
| M | SLEEVE_M_PROFIT_FACTOR_FLOOR (relaxed) | 1.0 | PF (relaxed) | IMMUTABLE | PR 13 |
| M | SLEEVE_M_OOS_IS_RATIO_FLOOR (relaxed) | 0.50 | OOS/IS (relaxed) | IMMUTABLE | PR 13 |
| M | SLEEVE_M_SAMPLE_FLOOR (relaxed) | 80 | sample (relaxed) | IMMUTABLE | PR 13 |
| M | SLEEVE_M_SHARPE_FLOOR | N/A | gate substitution | IMMUTABLE | PR 13 |
| M | SLEEVE_M_MAX_DD_CEILING | N/A | gate substitution | IMMUTABLE | PR 13 |

---

## 10. Sleeve MR — Pure Mean Reversion (skeleton; fail-closed)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| MR | SLEEVE_MR_MAX_DD_CEILING | 0.15 | MaxDD | IMMUTABLE | PR 7 |
| MR | SLEEVE_MR_HIT_RATE_FLOOR | 0.45 | hit | IMMUTABLE | PR 7 |
| MR | SLEEVE_MR_PROFIT_FACTOR_FLOOR | 1.4 | PF | IMMUTABLE | PR 7 |
| MR | SLEEVE_MR_SHARPE_FLOOR | 1.0 | Sharpe | IMMUTABLE | PR 7 |
| MR | SLEEVE_MR_MIN_TRADES | 150 | sample | IMMUTABLE | PR 7 |
| MR | SLEEVE_MR_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 7 |
| MR | SLEEVE_MR_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 7 |
| MR | NOTIONAL_RISK_CAP | 0.020 | sizing | IMMUTABLE | PR 7 |
| MR | THETA_HAIRCUT_BPS | 18.0 | friction | MUTABLE | PR 7 |
| MR | SLIPPAGE_BPS | 8.0 | friction | MUTABLE | PR 7 |
| MR | MAX_UNIVERSE_ADX | 25.0 | regime gate | IMMUTABLE | PR 7 |

---

## 11. Sleeve QB — Quality Breakout (skeleton; fail-closed)

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| QB | SLEEVE_QB_HIT_RATE_FLOOR | 0.45 | hit | IMMUTABLE | PR 12 |
| QB | SLEEVE_QB_PROFIT_FACTOR_FLOOR | 1.40 | PF | IMMUTABLE | PR 12 |
| QB | SLEEVE_QB_SHARPE_FLOOR | 1.00 | Sharpe | IMMUTABLE | PR 12 |
| QB | SLEEVE_QB_MAX_DD_CEILING | 0.15 | MaxDD | IMMUTABLE | PR 12 |
| QB | SLEEVE_QB_MIN_TRADES | 150 | sample | IMMUTABLE | PR 12 |
| QB | SLEEVE_QB_T_STAT_FLOOR | 2.00 | t-stat | IMMUTABLE | PR 12 |
| QB | SLEEVE_QB_OOS_IS_RATIO_FLOOR | 0.70 | OOS/IS | IMMUTABLE | PR 12 |
| QB | QUARTER_KELLY_NOTIONAL_CAP | 0.020 | sizing | IMMUTABLE | PR 12 |
| QB | PER_NAME_HARD_CAP_USD | 300.0 | per-name cap | IMMUTABLE | PR 12 |
| QB | QUALITY_TIER_FCF_FLOOR | 0.0 | fundamentals | MUTABLE | PR 12 |
| QB | QUALITY_TIER_EBITDA_MARGIN_FLOOR | 0.10 | fundamentals | MUTABLE | PR 12 |
| QB | QUALITY_TIER_ROIC_FLOOR | 0.10 | fundamentals | MUTABLE | PR 12 |
| QB | QUALITY_TIER_EPS_STABILITY_FLOOR | 0.50 | fundamentals | MUTABLE | PR 12 |

---

## 12. Sleeve 0DTE — SPX Same-Day (§2.7 dedicated tighter caps)

The 0DTE sleeve carries dedicated caps that are **tighter** than the §2.7 short-premium carve-out: 12% DD ceiling (vs 18% short-prem), 1.0% notional cap per day (vs 1.5% short-prem), 1.20 Sharpe floor (vs 1.00 cross-sleeve baseline), 250-trade minimum (vs 150 baseline).

| sleeve_id | constant_name | value | gate_floor | mutability | source_PR |
|-----------|---------------|-------|-----------|------------|-----------|
| 0DTE | **SLEEVE_0DTE_MAX_DD_CEILING** | **0.12** | MaxDD (dedicated) | IMMUTABLE | PR 14 |
| 0DTE | NOTIONAL_RISK_CAP_PER_DAY | 0.010 | sizing | IMMUTABLE | PR 14 |
| 0DTE | ASSIGNMENT_RISK_BPS | 20.0 | friction | IMMUTABLE | PR 14 |
| 0DTE | AUTO_LIQUIDATE_BPS | 8.0 | friction | IMMUTABLE | PR 14 |
| 0DTE | GAMMA_TAIL_BPS | 12.0 | friction | IMMUTABLE | PR 14 |
| 0DTE | SLEEVE_0DTE_HIT_RATE_FLOOR | 0.65 | hit | IMMUTABLE | PR 14 |
| 0DTE | SLEEVE_0DTE_PROFIT_FACTOR_FLOOR | 1.40 | PF | IMMUTABLE | PR 14 |
| 0DTE | SLEEVE_0DTE_SHARPE_FLOOR | 1.20 | Sharpe (tighter) | IMMUTABLE | PR 14 |
| 0DTE | SLEEVE_0DTE_MIN_TRADES_FLOOR | 250 | sample (tighter) | IMMUTABLE | PR 14 |
| 0DTE | TIME_STOP_HARD_ET | "15:30" | exit | IMMUTABLE | PR 14 |
| 0DTE | DEFENSIVE_SIGMA | 1.5 | exit | MUTABLE | PR 14 |
| 0DTE | ENTRY_WINDOWS_ET | `("09:45-10:15", "12:00-12:30", "14:00-14:30")` | discretised entries | IMMUTABLE | PR 14 |

---

## 13. §2.7 Carve-Out Summary

The §2.7 carve-outs are documented here as the canonical reference. The Hypothesis Agent **must** read this section before perturbing any constant on a §2.7 sleeve.

### 13.1 Short-premium 18% DD carve-out — applies to D, I39, I78
Standard cross-sleeve `MAX_DD_CEILING` is `0.15`. Short-premium sleeves persist higher path-dependent drawdown by construction; the carve-out lifts the ceiling to `0.18` for D, I39, and I78 only. No other gate floor is relaxed.

### 13.2 Sleeve M tail-hedge gate substitution
The standard 8-gate filter is unfit for an insurance leg that runs negative-EV in calm regimes. For Sleeve M:
- Positive-EV gate → **replaced** with `TailHedgeEffectiveness` (bottom-decile-of-book-PnL hit-rate ≥ 0.70, PF ≥ 1.0, samples ≥ 80, annualised cost ≤ 1.5% of NAV).
- `Sharpe` floor → **N/A**.
- `MaxDD` ceiling → **N/A**.
- `Sample` floor relaxed from 150 → 80.
- `Hit-rate` floor relaxed from 0.45 → 0.10.
- `PF` floor relaxed from 1.40 → 1.00.
- `OOS/IS` ratio floor relaxed from 0.70 → 0.50.

### 13.3 0DTE dedicated tighter caps
Independent of §2.7 short-premium carve-out:
- `MAX_DD_CEILING` = 0.12 (vs 0.18 short-prem).
- `NOTIONAL_RISK_CAP_PER_DAY` = 0.010 (vs 0.015 short-prem).
- `Sharpe` floor 1.20 (vs 1.00 baseline).
- `Min trades` 250 (vs 150 baseline).
- `Hit-rate` floor 0.65 (vs 0.50/0.55 short-prem).
- Hard time-stop 15:30 ET; no overnight carry; 3 discretised entry windows.

---

## 14. Mutability Classification — Hypothesis Agent Allowlist

The Hypothesis Agent may perturb only the rows tagged `MUTABLE` above. Across all 12 sleeves, the mutable surface is:

- Per-sleeve friction parameters: `THETA_BLEED_BPS_PER_DAY`, `SPREAD_HAIRCUT_BPS`, `THETA_HAIRCUT_BPS`, `SLIPPAGE_BPS`, `DEFAULT_BID_ASK_HALF_SPREAD_BPS`, `DEFAULT_COMMISSION_PER_CONTRACT_USD`.
- Sleeve A trade-management: `TIME_STOP_DAILY_DTE`, `TIME_STOP_WEEKLY_DTE`, `UPPER_BARRIER_PCT`.
- Sleeve M regime detectors: `CREDIT_SPREAD_BREACH_BPS`, `REALISED_VOL_ZSCORE_BREACH`.
- Sleeve QB fundamentals tier: `QUALITY_TIER_*` floors.
- Sleeve 0DTE defensive scaling: `DEFENSIVE_SIGMA`.

Everything else — gate floors, sizing caps, ensemble lookbacks, regime gates, DTE bands, entry windows — is `IMMUTABLE` until amended by Charles.

---

## 15. Counts

- 12 sleeves cataloged (A, A2, B1, B3, B4, D, I39, I78, M, MR, QB, 0DTE).
- 11 sleeves shipped through Phase 2 research pipeline (A is the legacy validated sleeve).
- 3 sleeves (D, I39, I78) carry the §2.7 short-premium 18% DD carve-out.
- 1 sleeve (M) carries the §2.7 tail-hedge gate-substitution carve-out.
- 1 sleeve (0DTE) carries dedicated tighter caps (independent of §2.7).
- ~140 locked constants across all 12 sleeves.
- ~15 mutable parameters available to the Hypothesis Agent.
