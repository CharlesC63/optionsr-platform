# Hypothesis 002 — Sleeve A: Multi-lookback EMA-stack trend-long expectancy after IV friction

**Filed:** 2026-04-30
**Filed by:** Charles (drafting via Computer)
**Sleeve(s) affected:** A (Trend Long) — primary
**Status:** open
**Cross-references:**
- Hypothesis 001 (`experiments/hypotheses/001_ema_stack_dominance.md`) — the prior, simpler claim that the bare 8/13/21/34/55/89 EMA stack dominates random entry. This hypothesis (002) extends that claim with multi-lookback ensemble and IV-friction realism.
- `optionsr_logs/MASTER_LOG.md` decisions 1, 7, 10, 11
- `OptionsR_Rebuild_Master_Plan_v2.md` §10 (eight quality gates)
- `OptionsR_Sleeve_Research_Plan_v1.md` §1.1
- `OptionsUltra_Research_Platform_Report.md` §17, §18
- `optionsr_logs/specs/sleeve_scan_designs.md` §3 (Sleeve A scan)
- `experiments/sleeve_a/000_overview.md`

---

## Statement

> Across SPY plus the top-100 most-liquid US single-name optionable equities from 2020-01-01 to 2026-01-01, multi-lookback EMA-stack-confirmed trend-long entries (lookbacks [10, 20, 60, 120, 252]) with ≥ 4-of-6 TOS indicator-state confluence, executed as 30–90 DTE long calls (or 30Δ/50Δ debit verticals when 30d IV percentile > 60), produce positive expectancy after the 50% EV haircut and modeled IV friction (1× spread + $0.65/contract IBKR commission + $0.01/contract NYSE-arca fee), with per-trade Sharpe > 0.5 and 4-of-4 walk-forward folds positive.

The hypothesis is layered on top of Hypothesis 001 and **must beat Hypothesis 001** on out-of-sample Sharpe to justify the additional gating complexity. If Hypothesis 002's OOS Sharpe is below Hypothesis 001's bare-EMA-stack OOS Sharpe, the multi-lookback ensemble + 4-of-6 confluence is **not adding value** and the simpler signal wins.

The form follows the template from `experiments/hypotheses/template.md`:

> Across [SPY + top-100 liquid optionable US equities] from [2020-01-01 to 2026-01-01], [multi-lookback EMA-stack + ≥4/6 TOS confluence + 30–90 DTE long-call entries] dominate [random entry on the same names] by [per-trade Sharpe > 0.5 after EV haircut] under [IV friction + 50% haircut + walk-forward 4/4 folds].

---

## Background and motivation

The legacy backtest sample (`OptionsUltra_Research_Platform_Report.md` §17.2) showed:

- **EMA stack alone:** 6,964 trades, 57.9% accuracy, +1.08% mean 10-day return.
- **Squeeze fire alone:** 229 trades, no proven edge.

That sample established the EMA stack as the only statistically validated CTA signal in the legacy stack. It did **not** establish:

1. Whether the multi-lookback trend ensemble (returns over [10, 20, 60, 120, 252]) materially improves OOS Sharpe vs the single-frame EMA stack on its own.
2. Whether the 4-of-6 TOS-indicator confluence requirement adds incremental edge over the EMA stack, or whether it just shrinks sample size without improving Sharpe.
3. Whether the edge survives realistic IV friction (1× spread crossing + commissions + the SIG-style 50% EV haircut, per `OptionsUltra` §18.7 and `MASTER_LOG.md` critical rule 4).
4. Whether the edge survives walk-forward, CPCV, and DSR/PBO testing.

Hypothesis 001 only tests claim 1 in its simplest form (full vs partial EMA stack). Hypothesis 002 is the **launch-blocking** hypothesis: it must clear all four claims, and the result is what gates Sleeve A into live deployment.

---

## Predictions

If the hypothesis is true, the following observable patterns must hold. Each prediction has its own metric and threshold and is independently testable.

### Prediction 1 — Per-trade Sharpe after friction

The per-trade Sharpe of trades passing all 8 sleeve scan gates from `000_overview.md` §8 — including the 4-of-6 TOS confluence and the multi-lookback agreement — is greater than 0.5 after modeled IV friction and the 50% EV haircut, on the SPY+top-100 universe pooled, over 2020-01-01 to 2026-01-01.

- **Metric:** Per-trade Sharpe = mean(P&L per trade) / std(P&L per trade), trades pooled across symbols, calendar year-stratified for variance estimate.
- **Threshold:** > 0.5.
- **Friction model:** 1× spread crossing (mid for first cut; 0.7 mark-to-mid for stress) + $0.65 IBKR commission + $0.01 fee per contract round-trip; full slippage spec in `003_backtest_design.md` §3.

### Prediction 2 — Multi-lookback ensemble dominance

The ensemble trend score (mean of 5 standardized trend-score z-scores at lookbacks [10, 20, 60, 120, 252]) produces a higher OOS Sharpe than any of the five single-lookback trend scores when used as the trend gate.

- **Metric:** Walk-forward OOS Sharpe per ensemble configuration; reported in `004_walk_forward_design.md` §6.
- **Threshold:** ensemble OOS Sharpe > best single-lookback OOS Sharpe (Gate 5 criterion (a) in `OptionsR_Rebuild_Master_Plan_v2.md` §10).

### Prediction 3 — 4-of-4 walk-forward folds positive

All four out-of-sample walk-forward folds (252-bar train / 63-bar OOS, rolling) produce positive OOS Sharpe.

- **Metric:** Number of OOS folds with Sharpe > 0; zero folds with Sharpe < −0.2.
- **Threshold:** 4 of 4 positive (Gate 4 criterion in `OptionsR_Rebuild_Master_Plan_v2.md` §10).

### Prediction 4 — Random-entry baseline degrades

A random-entry baseline (uniform draws of entry days on the same universe, same DTE/structure, same exit rules) produces per-trade Sharpe in [−0.2, +0.2] under the same friction model. The signal must beat the random baseline by at least 0.4 Sharpe units after friction.

- **Metric:** Δ Sharpe = signal Sharpe − random-baseline Sharpe.
- **Threshold:** Δ ≥ 0.4 after friction; random-baseline Sharpe ∈ [−0.2, +0.2].

### Prediction 5 — Survives the 50% EV haircut

The post-haircut EV (where every per-trade win-rate estimate is reduced by the SIG-style 50% haircut from `OptionsUltra` §18.7) is still positive and clears Gate 7.

- **Metric:** Mean haircut-EV per trade across the full backtest > 0; 95% confidence interval excludes 0.
- **Threshold:** post-haircut EV > 0 with 95% CI strictly positive on > 80% of walk-forward folds.

---

## Decision criteria (all must hold)

If **all** of the following are true, Hypothesis 002 is confirmed and Sleeve A advances to:
1. Optuna parameter search on the locked search space (`006_optuna_search_space.md`)
2. CPCV final validation (`005_cpcv_design.md`)
3. Live shadow mode + first-week throttle (`010_first_week_throttle.md`)

- **DC-1.** Per-trade Sharpe > 0.5 after friction and 50% haircut.
- **DC-2.** Walk-forward 4-of-4 folds positive (Gate 4).
- **DC-3.** Ensemble OOS Sharpe > best single-lookback OOS Sharpe (Gate 5 criterion (a)); every individual lookback OOS Sharpe > 0 (Gate 5 criterion (b)); Sharpe range across lookbacks < 50% of the mean (Gate 5 criterion (c)); leave-one-out Sharpe drop < 20% (Gate 5 criterion (d)).
- **DC-4.** CPCV positive: ≥ 80% of 45 combinatorial paths show positive OOS Sharpe (Gate 1).
- **DC-5.** DSR > 0 at 90% confidence (Gate 2).
- **DC-6.** PBO < 0.5; preferably PBO < 0.15 (Gate 3).
- **DC-7.** Random-entry baseline Sharpe ∈ [−0.2, +0.2] AND Δ Sharpe ≥ 0.4 (Prediction 4).
- **DC-8.** Hypothesis 002 OOS Sharpe ≥ Hypothesis 001 OOS Sharpe (i.e., the additional confluence gating did not destroy edge).

---

## Rejection conditions (any one kills the hypothesis)

A single failed rejection condition kills the hypothesis. Do **not** retune to recover — that is overfitting (`MASTER_LOG.md` reference to `OptionsUltra` §17 honesty pivot). Move to the cemetery (`experiments/cemetery/`) and write a short post-mortem.

- **RC-1.** Per-trade Sharpe < 0.3 after friction and haircut.
- **RC-2.** Any walk-forward fold OOS Sharpe < −0.2.
- **RC-3.** Random-entry baseline Sharpe > 0.5 (signal is the trend in the universe, not the gating logic).
- **RC-4.** Result swings sign with a ±1 bar timing shift on entry (fragile, overfit to the entry bar).
- **RC-5.** Hypothesis 002 OOS Sharpe < Hypothesis 001 OOS Sharpe by more than 0.2 (the 4-of-6 confluence + multi-lookback gating is destroying value vs the simpler signal). In that case, the simpler signal wins and we deploy that instead, with the 4-of-6 logic moved back into Phase 2 ablation.
- **RC-6.** Drop-one-lookback test reduces ensemble Sharpe by > 20% for any lookback (Gate 5 criterion (d) failure — the ensemble is dominated by a single lookback and is not actually multi-lookback).
- **RC-7.** PBO > 0.5 (Gate 3 failure — the result is more likely overfit than not).
- **RC-8.** Post-haircut EV not statistically distinguishable from zero (95% CI includes 0).

---

## Test plan

### Universe and data

- **Universe:** SPY + top-100 single-name US optionable equities ranked by trailing 12-month options ADV in contracts. Rebalanced annually using December-31 ranks. Static within each calendar year for backtest reproducibility.
- **Date range:** 2020-01-01 to 2026-01-01 (six years, ~1,512 trading days).
- **Bar frequency:** Daily bars for trend qualification (lookback set [10, 20, 60, 120, 252]); 15-minute bars for entry timing within the day.
- **Data source:** Massive (research only; `MASTER_LOG.md` decision 3) for the historical backtest. UW data is **not used** at the scan layer; UW is downstream filter only.
- **Options chain data:** Massive option NBBO + open interest + IV surface. For every entry signal, the engine pulls the actual chain at the bar's close timestamp and selects the contract per the structure rules in `003_backtest_design.md` §6.
- **Earnings calendar:** Massive earnings calendar; entries within 7 days of earnings excluded.

### Implementation

- **Library:** `libs/optionsr_bt/` (Phase 2 engine, currently a Phase 0 stub per `MASTER_LOG.md` 2026-04-30 22:50 entry).
- **Indicator implementations:** `libs/optionsr_core/indicators/` — all seven TOS indicators (parity gate ≥ 99% per `MASTER_LOG.md` decision 11). Indicator-stack reads use these implementations directly.
- **Sleeve YAML:** `configs/sleeves/sleeve_A.yaml` (post-validation, not committed yet).
- **Scan implementation:** `services/scanner/sleeves/sleeve_a.py` (Phase 2; spec at `optionsr_logs/specs/scan_sleeve_a.yaml`).
- **Engine assumptions:** see `003_backtest_design.md` (slippage, commissions, fills, position sizing, exit rules).
- **Random baseline:** 1,000 random draws of entry-day per fold, same universe, same DTE/structure, same exits. Reported with mean, median, and 95% confidence band.

### Walk-forward design

- **Train window:** 252 bars (~1 calendar year).
- **OOS window:** 63 bars (~3 calendar months).
- **Step size:** 63 bars (rolling, no overlap on test).
- **Anchoring:** rolling (not anchored). The training window slides forward each step.
- **Total folds across 2020-2026:** approximately (1512 − 252) / 63 = 20 folds. Per Gate 4, we report headline metrics on the four "feature" folds aligned to calendar quarters Q1-2024, Q2-2024, Q3-2024, Q4-2024 OOS, with the prior 252 bars as train. The remaining folds form the supporting evidence.
- Detail in `004_walk_forward_design.md`.

### CPCV design

- **N groups:** 10.
- **k test groups:** 2.
- **Embargo:** 1% of total bars (~15 bars) on each side of every test group.
- **Purge gap:** 5 bars (longer than the entry-to-fill latency to prevent label leakage).
- **Total combinatorial paths:** C(10, 2) = 45 paths.
- **Pass criterion:** ≥ 80% of paths with positive OOS Sharpe (Gate 1).
- Detail in `005_cpcv_design.md`.

### Optuna search space

Per `MASTER_LOG.md` decision 10, ML scope is Optuna + HMM + SHAP + Phase-3 Thompson sizing. **No price prediction. No RL. No AutoML.** Optuna tunes only the parameters explicitly listed in `006_optuna_search_space.md`. The EMA stack 8/13/21/34/55/89 is **not** tunable — it is locked by the indicator parity gate. What is tunable: confluence threshold (4-of-6 vs 5-of-6), entry-window distances, exit barriers, trailing window for breadth, and structure-selection IV cutoff.

---

## Result table

To be filled by `004_walk_forward_design.md` execution in Phase 2.

| Field | Value |
|---|---|
| Per-trade Sharpe (pooled, after friction + haircut) | TBD |
| Hit rate | TBD |
| Avg win | TBD |
| Avg loss | TBD |
| Max drawdown | TBD |
| CPCV % paths positive | TBD |
| DSR | TBD |
| PBO | TBD |
| Walk-forward folds positive (Gate 4) | TBD |
| Ensemble OOS Sharpe vs best single-lookback (Gate 5a) | TBD |
| Random-entry baseline Sharpe (Prediction 4) | TBD |
| Δ Sharpe over random | TBD |
| Hypothesis 002 OOS Sharpe vs Hypothesis 001 OOS Sharpe | TBD |
| Post-haircut EV mean and 95% CI | TBD |

## Decision

Pending Phase 2 backtest execution.

## Cross-references

- `MASTER_LOG.md` decisions: 1, 7, 10, 11; critical rules 1–8 (gates), 14–16 (kill switch, hard cap, shadow mode)
- `OptionsR_Rebuild_Master_Plan_v2.md` §10 (eight quality gates), §11 (compounding plan)
- `OptionsR_Sleeve_Research_Plan_v1.md` §1.1 (Sleeve A original scope)
- `OptionsUltra_Research_Platform_Report.md` §17 (EMA-stack pivot), §18 (SIG EV/sizing)
- `charles_tos_indicators_source.md` — full math for all 7 indicators
- `optionsr_logs/specs/sleeve_scan_designs.md` §3 (scan filter)
- Hypothesis 001 (`experiments/hypotheses/001_ema_stack_dominance.md`) — bare EMA-stack baseline; Hypothesis 002 must outperform 001
- Sleeve YAML: `configs/sleeves/sleeve_A.yaml` (post-validation)
- Indicator implementations: `libs/optionsr_core/indicators/` (parity gate ≥99% per decision 11)
- Backtest engine: `libs/optionsr_bt/` (Phase 2)
