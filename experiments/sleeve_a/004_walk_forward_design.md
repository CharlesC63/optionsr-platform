# Sleeve A — Walk-Forward Design

**Phase:** 1 (Research, planning only)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `experiments/sleeve_a/001_hypothesis.md` — hypothesis tests gated by walk-forward
- `experiments/sleeve_a/003_backtest_design.md` — engine the walk-forward calls
- `experiments/sleeve_a/006_optuna_search_space.md` — parameter grid being walk-forwarded
- `OptionsR_Rebuild_Master_Plan_v2.md` §10 (Gate 4: walk-forward 4/4 folds positive)
- `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.5

---

## 1. Purpose

Walk-forward analysis is the primary defense against curve-fitting in Sleeve A. CPCV (`005_cpcv_design.md`) is the secondary defense — combinatorial paths probe deeper but require more compute. Walk-forward is the cheaper, interpretable check: split history into non-overlapping training and out-of-sample (OOS) windows, tune on training, freeze parameters, evaluate OOS.

**Gate 4** of the eight quality gates (`OptionsR_Rebuild_Master_Plan_v2.md` §10) requires:
- All four walk-forward folds OOS-positive (Sharpe > 0).
- Zero folds with OOS Sharpe < −0.2.

This doc specifies the exact fold layout, parameter grid handoff, anchoring policy, and how Sleeve A clears Gate 4.

## 2. Window sizes

Per the task spec:
- **Training window:** 252 bars (~1 calendar year of trading days).
- **Out-of-sample window:** 63 bars (~3 calendar months).
- **Step size:** 63 bars (rolling, no test-window overlap).

Rationale for these sizes:
- 252 is the canonical 1-year window. Sleeve A holds positions 30–60 days; the training window must contain at least 4× the hold period to give Optuna a usable trade count per trial. 252 bars ≈ 4–8 hold periods.
- 63 bars ≈ 1 calendar quarter. Short enough that 4 OOS quarters span 1 calendar year (matching Gate 4's "4 folds" requirement) and long enough to host ≥ 5 representative Sleeve A trades per fold (legacy hit rate ≈ 1 trade per 12 trading days × 100 names = many trades per fold; per-name within-fold trades is the binding count for variance).

## 3. Total fold layout

Across 2020-01-01 to 2026-01-01 (~1,512 trading days) with 252 train + 63 step:

```
Fold 1:  train 2020-01-01..2020-12-31  →  OOS 2021-01-01..2021-03-31
Fold 2:  train 2020-04-01..2021-03-31  →  OOS 2021-04-01..2021-06-30
Fold 3:  train 2020-07-01..2021-06-30  →  OOS 2021-07-01..2021-09-30
...
Fold 20: train 2024-10-01..2025-09-30  →  OOS 2025-10-01..2025-12-31
```

Approximately **20 folds** in total. (Exact count depends on calendar bar counts.) Implementation: rolling window where every `step_size` bars produces a new (train, OOS) tuple.

### 3.1 Feature folds (Gate 4 evaluation)

Per Gate 4 wording, "all four walk-forward folds positive". The 20-fold layout is broader than 4 folds. Resolution:

- **Headline 4 feature folds** are the four 2024 OOS quarters: Q1, Q2, Q3, Q4 — using the prior 252 bars as training each. These are the folds Gate 4 is scored on. They span the most recent calendar year of OOS (data closest to live deployment).
- **Supporting 16 folds** (2021-2023, 2025) are reported as a robustness curve: count of OOS-positive folds, distribution of fold Sharpe, P95 drawdown across folds. They are diagnostic, not Gate-4 binding.

This split was chosen because 4 contiguous OOS quarters cleanly map Gate 4's "4 folds" specification while still spanning a full calendar year of OOS. The 2024 calendar year contains both quiet trend regimes and the August 2024 mini-correction — heterogeneous enough to be informative.

### 3.2 Anchoring policy

**Rolling, not anchored.** Each fold's training window is the prior 252 bars (no further back). Rationale:

- Anchored walk-forward (training window starts at history start and grows) would let the 2020 COVID crash dominate every later fold's parameter fit. Sleeve A is a trend strategy; bear-market behavior is critical to learn but should not dominate parameter tuning for a 2024 OOS fold.
- Rolling forces the strategy to re-learn each year, which is more honest about regime change.

### 3.3 Hold-out (untouched)

Per `002_data_spec.md` §2.3, **2026-01-01 onward** is the locked hold-out. It is consumed exactly once at the final go/no-go review before live cutover. It is **not** used in any walk-forward fold. The 4 feature folds and 20 total folds all sit inside 2020–2025-12-31.

## 4. What happens inside each fold

```
┌───────────────────────────────────────────────────────┐
│ Fold k: train [t_start, t_end], OOS [t_end+1, t_oos]  │
├───────────────────────────────────────────────────────┤
│ 1. Materialize features for [t_start, t_oos]          │
│ 2. Run Optuna study on training window only:          │
│    - 200 trials                                       │
│    - search space per 006_optuna_search_space.md      │
│    - objective = post-friction Sharpe on training     │
│    - prune bad trials at 50 trades                    │
│ 3. Lock best parameter set θ_k                        │
│ 4. Run backtest with θ_k on OOS window                │
│ 5. Record OOS metrics (Sharpe, hit rate, DD, EV)      │
│ 6. Record θ_k for stability analysis (§6)             │
└───────────────────────────────────────────────────────┘
```

**No look-ahead.** Training fold's last bar is t_end. OOS evaluation may not access any bars > t_end during parameter tuning. The CI "future shadow" test enforces.

**Single-pass parameters.** Once θ_k is locked at step 3, it is **frozen** for the OOS run. No re-tuning during the OOS evaluation. The OOS evaluation may not even read the OOS labels until after the trades close.

## 5. Parameter grid (handed to Optuna per fold)

Detail in `006_optuna_search_space.md`. Summary:

| Parameter | Type | Range / set |
|---|---|---|
| `confluence_threshold` | int | {4, 5, 6} (TOS confluence count required) |
| `pullback_atr_mult` | float | [0.25, 0.75] |
| `breakout_vol_multiple` | float | [1.1, 1.6] |
| `triple_barrier_upper` | float | [0.40, 0.80] (frac of debit) |
| `triple_barrier_lower` | float | [0.40, 0.60] (frac of debit) |
| `time_barrier_days_daily` | int | [21, 45] |
| `time_barrier_days_weekly` | int | [45, 75] |
| `iv_pct_long_call_cap` | int | [25, 40] |
| `iv_pct_vertical_cap` | int | [55, 75] |
| `cooldown_days` | int | [0, 10] |
| `ensemble_agree_min` | int | {3, 4, 5} |
| `endpoint_required` | bool | {True, False} (the §5.3 shortest+longest rule) |

**Locked, not tunable** (per `MASTER_LOG.md` decision 11 indicator parity + critical rule 6 multi-lookback set):
- EMA stack 8/13/21/34/55/89.
- Multi-lookback set [10, 20, 60, 120, 252].
- Slippage and commission constants.
- Sizing tier (eighth-Kelly for v1).
- The 6 EV gates and their thresholds (`007_ev_gates.md`).
- The eight scan gates' identity (the *thresholds* inside two of them are tunable above; the rules themselves are not).

## 6. Parameter stability across folds

Per Gate 5d (`OptionsR_Rebuild_Master_Plan_v2.md` §10) and the spirit of robust walk-forward, the engine reports:

- **θ-distance metric.** Pairwise euclidean distance (after standardization) between θ_k for adjacent folds. Large jumps are a warning sign — the strategy is "finding" a new optimum each quarter, which is a regime-fit risk.
- **Best-parameter-mode.** The most-common categorical setting for each integer/categorical parameter across the 20 folds. If `confluence_threshold` is 5 in 18 of 20 folds, that's the operational default. If it varies wildly, the parameter is unstable and should be pinned (or the search space narrowed).

**Decision rule:** before promoting Sleeve A to live, the operational parameter set is the **modal** parameter set across the 20 folds, not the parameter set from the most recent fold. This is a defense against last-fold-overfit.

## 7. Overfitting metrics

### 7.1 PBO target

**Probability of Backtest Overfitting** per Bailey & López de Prado (Ch. 11, *Advances in Financial Machine Learning*).

- **Target:** PBO < 0.5 (Gate 3).
- **Preferred:** PBO < 0.15.
- **Method:** combinatorial PBO bootstrap on the in-sample Sharpe ranks across Optuna trials per fold. Pseudo-code:
  ```
  for each fold:
      collect (train_sharpe_i, oos_sharpe_i) for each Optuna trial i
      compute the rank of best-IS trial in OOS
      probability that the best-IS-trial fails OOS-rank-median = PBO contribution
  PBO = aggregated across folds
  ```
- **Engine output column:** `WalkForwardResults.pbo`.

### 7.2 DSR target

**Deflated Sharpe Ratio** per Bailey & López de Prado (Ch. 14).

- **Target:** DSR > 0 at 90% confidence (Gate 2).
- **Method:** correct the maximum observed Sharpe across all Optuna trials for the multiplicity of trials run, the trial-Sharpe variance, and the trial-Sharpe skew/kurtosis. The deflated value must be > 0.
- **Trials count:** 200 trials × 20 folds = 4,000 trial invocations. The deflation is non-trivial. Sleeve A must show real edge to clear DSR > 0.
- **Engine output column:** `WalkForwardResults.dsr`.

### 7.3 IS-OOS Sharpe correlation

A simpler diagnostic: across all Optuna trials in a fold, compute corr(IS Sharpe, OOS Sharpe). Positive correlation = signal carries OOS; near-zero or negative correlation = trials are noise.

**Reporting threshold:** average IS-OOS Sharpe correlation across the 4 feature folds > 0.3 is "signal carries"; < 0 is a red flag.

### 7.4 Random-baseline comparator

Per `001_hypothesis.md` Prediction 4: 1,000 random-entry draws per fold, same universe and same exits. The signal must beat the random baseline by ≥ 0.4 Sharpe units.

This is a stronger test than DSR alone. A strategy can clear DSR > 0 yet still be only marginally above random; the 0.4-Sharpe-units gap requires meaningful separation.

## 8. Output schema

Walk-forward writes one row per fold to `experiments/sleeve_a/results/{run_id}/walk_forward.parquet`:

| Column | Type | Description |
|---|---|---|
| `fold_id` | int | 1..20 |
| `is_feature_fold` | bool | True for the 4 Gate-4 feature folds |
| `train_start`, `train_end` | date |  |
| `oos_start`, `oos_end` | date |  |
| `theta_k` | json | Locked parameter set |
| `oos_n_trades` | int |  |
| `oos_sharpe_mid` | float | Stress=mid fill |
| `oos_sharpe_stress` | float | Stress=0.7 mark-to-mid |
| `oos_hit_rate` | float |  |
| `oos_avg_win_dollars`, `oos_avg_loss_dollars` | float |  |
| `oos_max_dd` | float |  |
| `oos_ev_haircut_mean` | float |  |
| `oos_ev_haircut_ci_low` | float | 95% CI lower bound |
| `random_baseline_sharpe_mean` | float |  |
| `random_baseline_sharpe_p95` | float |  |
| `is_oos_sharpe_corr` | float | (across the fold's Optuna trials) |
| `n_trials` | int | Optuna trial count for this fold |

Aggregate across folds is written to `walk_forward_summary.parquet`:

| Column | Description |
|---|---|
| `gate_4_feature_folds_positive` | int (must be 4 to pass) |
| `gate_4_min_oos_sharpe` | float (must be > −0.2 to pass) |
| `gate_3_pbo` | float (must be < 0.5) |
| `gate_2_dsr` | float (must be > 0) |
| `delta_sharpe_vs_random_mean` | float (must be ≥ 0.4) |

The Phase 2 CI test asserts each of these on a frozen golden fixture before merge.

## 9. Failure modes and what they signal

| Symptom | Likely cause | Action |
|---|---|---|
| 4/4 feature folds positive but PBO > 0.5 | Optuna found IS-bait that doesn't carry OOS | Tighten search space; remove unstable parameters from the grid |
| 3/4 feature folds positive, one fold strongly negative | Regime-specific failure in the bad fold | Check what regime; if regime is RISK_OFF and Sleeve A pause logic was on, fold may be misleadingly bad — re-run with pause logic active |
| Headline Sharpe high but DSR < 0 | Multiplicity correction killed it | Reduce trial count; widen prior on the parameters that drove the trial inflation |
| Random-baseline Sharpe also > 0.5 | Universe itself is in a strong uptrend; signal is the universe, not the gating | Add bear-fold weighting or include 2022 fold in feature folds |
| θ_k swings wildly across folds | Parameter unstable; signal is noise | Pin the unstable parameters to a justified default; re-run |
| OOS hit rate << train hit rate (50%+ drop) | Severe overfitting | Reject; cemetery |

## 10. Compute budget

- 200 Optuna trials × 20 folds = 4,000 backtest invocations (per Optuna study).
- Engineering target (`003_backtest_design.md` §11): one full backtest in ~15 min.
- Total wall-clock: 1,000 hours single-threaded; 60 hours with 16-way parallelism; ~24 hours with 32-way.
- One full Optuna study fits in a weekend on a 32-core machine. This is the budget Charles must approve in `006_optuna_search_space.md` §10.

## 11. Open questions Charles must close

1. **Feature folds: 2024 quarters vs spread across years.** Default is 4 contiguous 2024 quarters. Alternative: one fold each from 2021, 2022, 2023, 2024 — better regime diversity for Gate 4 but harder to interpret as "the most recent year".
2. **Anchoring.** Default rolling. Confirm.
3. **Random-baseline draws per fold.** 1,000 is the default. Is 5,000 (more variance reduction) worth the wall-clock?
4. **PBO method.** Bailey & López de Prado bootstrap. Confirm.
5. **DSR confidence level.** 90% default. 95% is stricter but harder to clear.
6. **Modal-θ for live deployment vs last-fold-θ.** Spec is modal. Confirm.
7. **Stress-fill Sharpe in Gate 4.** Spec requires both mid and stress to be 4-of-4 positive. Confirm or relax to stress-only.
