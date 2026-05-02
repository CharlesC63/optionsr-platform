# Sleeve A — Optuna Search Space

**Phase:** 1 (Research, planning only)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `experiments/sleeve_a/003_backtest_design.md` — engine being tuned
- `experiments/sleeve_a/004_walk_forward_design.md` — caller of Optuna per fold
- `experiments/sleeve_a/005_cpcv_design.md` — caller of Optuna per CPCV path
- `optionsr_logs/MASTER_LOG.md` decision 10 (ML scope: Optuna + HMM + SHAP + Phase-3 Thompson; **no price prediction, no RL, no AutoML**)
- `optionsr_logs/MASTER_LOG.md` decision 11 (indicator parity ≥ 99% — locks indicator math)

---

## 1. Scope of Optuna in Sleeve A

Per `MASTER_LOG.md` decision 10, the ML scope across the platform is:

> Optuna tuning + HMM regime + SHAP diagnostics + Phase-3 Thompson sizing. **No price prediction, no RL, no AutoML.**

Optuna's role in Sleeve A is **hyperparameter search over deterministic indicator-based rules**. It does not fit a model that maps features to predicted returns. It does not select features. It does not generate signals. It selects values for a small number of human-interpretable thresholds and integer rules.

Every parameter in the search space below is something a human trader could write down on a napkin. If a parameter ever appears that requires more than two minutes of explanation to a non-quant trader, it does not belong in this search space — that is the line that separates Optuna tuning from price prediction.

## 2. What is locked (not tunable)

These are constants. Optuna may not search over them. They are loaded from configuration as fixed values.

### 2.1 Indicator math (per `MASTER_LOG.md` decision 11)

- The 7 TOS indicators' math, including:
  - EMA stack lengths {8, 13, 21, 34, 55, 89}
  - RAF stochastic lengths (5,3 / 8,5 / 17,5)
  - 10x Bars DMI/ADX thresholds
  - Hi/Lo Pro Stochastic lengths (14, 28)
  - Squeeze BB and Keltner ATR multiples (1.0, 1.5, 2.0)
  - Quant Pivots calculation period (30, or 10 for Q/Y)
  - Momentum Continuation BB (20, 2σ) and MACD (12,26,9) windows

These are **locked by parity**. Changing them voids the > 99% bar-by-bar parity gate.

### 2.2 Multi-lookback set (per `MASTER_LOG.md` critical rule 6)

- Trend lookback set: **[10, 20, 60, 120, 252]** — locked.
- Ensemble weighting: equal-weight unless walk-forward strictly beats equal-weight in robustness; equal-weight is the default and Sleeve A v1 uses equal-weight only.

### 2.3 Sizing and friction (per `MASTER_LOG.md` critical rules 7, 8, 15)

- Sizing tier: eighth-Kelly (0.125 × full Kelly).
- Per-name hard cap: $300.
- Per-name relative cap: 5% of bankroll.
- Per-sleeve cap: 25% of bankroll.
- Per-day risk cap: 2% of bankroll.
- Vega cap: 1% bankroll per IV-point vega = $60 per IV pt.
- IBKR commission: $0.65/contract; OCC fee: $0.01/contract.

### 2.4 EV gate thresholds (per `OptionsUltra` §18.7 and `007_ev_gates.md`)

- 50% EV haircut (the haircut **fraction** is locked; what changes is whether a trade clears the haircut, not the haircut depth).
- Two-sided self-quote spread cap: ±15% of mid (`OptionsUltra` §18.6).
- Spread/mid cap on entry: ≤ 5% on long leg.

### 2.5 Universe and bar frequencies (per `002_data_spec.md`)

- Universe: SPY + top-100 (annual rebalance).
- Bar frequencies: 1D primary, 15m for entry refinement.

## 3. What IS tunable (Optuna search space)

The full search space is small by design (12 parameters) so the multiplicity correction in DSR (`004_walk_forward_design.md` §7.2) is not punishing.

### 3.1 Confluence and ensemble parameters

| Parameter | Type | Range | Default | Prior |
|---|---|---|---|---|
| `confluence_threshold` | int | {4, 5, 6} | 4 | uniform |
| `ensemble_agree_min` | int | {3, 4, 5} | 4 | uniform |
| `endpoint_required` | bool | {True, False} | True | Bernoulli(0.5) |

`confluence_threshold` controls how many of the 6 TOS indicator-state checks must fire. Setting 5 or 6 makes the scan more selective — fewer trades, hopefully higher hit rate.

`ensemble_agree_min` controls how many of the 5 trend lookbacks must be positive (out of [10, 20, 60, 120, 252]). Default 4-of-5 (Sleeve A scan spec); 5-of-5 is stricter, 3-of-5 is looser.

`endpoint_required` is the novel rule from `003_backtest_design.md` §5.3 — require both the shortest (10) and the longest (252) lookback to be positive even if `ensemble_agree_min` is met by interior lookbacks. If walk-forward shows this rule helps, we keep it; if it doesn't, we drop it.

### 3.2 Entry confluence parameters

| Parameter | Type | Range | Default | Prior |
|---|---|---|---|---|
| `pullback_atr_mult` | float | [0.25, 0.75] | 0.50 | log-uniform |
| `breakout_vol_multiple` | float | [1.1, 1.6] | 1.30 | uniform |
| `breakout_lookback_bars` | int | {15, 20, 25} | 20 | uniform |

`pullback_atr_mult`: distance from EMA21 within which a pullback entry triggers. The scan spec (`sleeve_scan_designs.md` §3) sets 0.5×ATR as the default.

`breakout_vol_multiple`: required volume vs 20-day average to validate a breakout. 1.30 is the default; 1.1 is permissive, 1.6 is strict.

`breakout_lookback_bars`: how many bars back the broken high must be from. 20 is the scan spec default; surrounding 15–25 are reasonable.

### 3.3 Exit barrier parameters

| Parameter | Type | Range | Default | Prior |
|---|---|---|---|---|
| `triple_barrier_upper` | float | [0.40, 0.80] | 0.60 | uniform |
| `triple_barrier_lower` | float | [0.40, 0.60] | 0.50 | uniform |
| `time_barrier_days_daily` | int | [21, 45] | 30 | uniform |
| `time_barrier_days_weekly` | int | [45, 75] | 60 | uniform |

`triple_barrier_upper`: profit target as fraction of debit. Range straddles legacy 0.40 and current default 0.60. Walk-forward picks.

`triple_barrier_lower`: stop as fraction of debit. Default 0.50.

Time barriers: hold periods. Sleeve A is short-to-medium swing.

### 3.4 Structure-selection parameters

| Parameter | Type | Range | Default | Prior |
|---|---|---|---|---|
| `iv_pct_long_call_cap` | int | [25, 40] | 30 | uniform |
| `iv_pct_vertical_cap` | int | [55, 75] | 60 | uniform |
| `dte_target_long_call` | int | {45, 60, 75, 90} | 60 | uniform |
| `dte_target_vertical` | int | {30, 45} | 45 | uniform |

`iv_pct_long_call_cap`: under this 30d-IV-percentile, prefer long call. Default 30 per `Sleeve_Research_Plan_v1.md` §1.1.4.

`iv_pct_vertical_cap`: above this, switch to debit vertical (or skip if > 80; the > 80 threshold is locked in §2.4 as not tunable).

DTE targets: walk-forward picks how aggressively to lengthen (more theta) or shorten (less premium).

### 3.5 Operational parameters

| Parameter | Type | Range | Default | Prior |
|---|---|---|---|---|
| `cooldown_days` | int | [0, 10] | 5 | uniform |
| `min_confluence_for_breakout` | int | {4, 5} | 5 | uniform |

`cooldown_days`: post-exit, how many trading days before re-entering same symbol. Default 5 (`003_backtest_design.md` §5.5).

`min_confluence_for_breakout`: breakouts at marginal confluence are deferred to watch list (`003_backtest_design.md` §5.2). Default requires confluence ≥ 5 for a breakout entry; pullback may proceed at 4.

## 4. Total search-space size

12 tunable parameters. The categorical/integer parameters yield ~150,000 distinct combinations; combined with float ranges Optuna's TPE sampler navigates a continuous-discrete space.

200 trials per Optuna study is the budget. TPE's behavior at 200 trials in a 12-D space is exploration-heavy in trials 1–60 and exploitation-heavy after. Pruning (median pruner at 50 trades per trial) removes obviously-bad trials early.

## 5. Optuna study configuration

```python
import optuna

study = optuna.create_study(
    direction="maximize",
    sampler=optuna.samplers.TPESampler(seed=0xC0FFEE),
    pruner=optuna.pruners.MedianPruner(
        n_startup_trials=20,    # don't prune before 20 trials of baseline
        n_warmup_steps=50,      # within a trial, don't prune before 50 trades
        interval_steps=10,
    ),
)
```

### 5.1 Objective

`objective = oos_sharpe_after_friction_and_haircut` on the **training fold**. CPCV/walk-forward then evaluates θ on the held-out OOS bars without any further tuning.

The objective is **not** raw Sharpe — friction and haircut are baked in so Optuna optimizes the metric Sleeve A is judged on.

### 5.2 Constraints

Optuna does not natively enforce constraints, but trials that produce:
- `n_trades < 20` on the training fold are penalized (returned objective = −1.0). Otherwise Optuna can find tiny no-trade parameter sets that look "good".
- `max_dd > 35%` on the training fold are penalized (returned objective = −0.5).
- Any gate failure (sleeve scan or EV gate) at every entry is penalized (returned objective = −1.0).

These penalties keep Optuna in the regime of meaningful trade samples.

## 6. Priors and search-space tuning

The priors above (uniform vs log-uniform) are first-pass. After Fold 1 of walk-forward, the engine logs the parameter distribution of the top 10% of trials. If a parameter's posterior is concentrated near a boundary, Charles widens or shifts the prior for subsequent folds. This is a Phase-2 operational discipline; spec it here so it isn't re-invented later.

## 7. SHAP for diagnostic only

Per `MASTER_LOG.md` decision 10, SHAP is in scope. For Sleeve A, SHAP is used **diagnostically** on the per-trade outcome regression: given a trade row's features (confluence count, trend ensemble z, IV percentile, regime state), what features are most associated with positive PnL? This is **not** used to generate signals — it is used to spot brittleness (e.g., "all our edge comes from the regime feature; if regime classifier is wrong we're dead").

SHAP values are written to `experiments/sleeve_a/results/{run_id}/shap_attribution.parquet` per fold and rendered into the research-lab IC heatmap (`OptionsR_Rebuild_Master_Plan_v2.md` §5).

## 8. What Optuna does NOT search

Forbidden, by `MASTER_LOG.md` decision 10:
- **Price prediction.** Optuna does not fit a model that says "this stock will return X% next week." Sleeve A is rule-based; Optuna picks rule thresholds.
- **Reinforcement learning.** No reward-shaped policy gradient. No bandit reward over time.
- **AutoML / NAS.** No architecture search over neural nets or boosted-tree variants.
- **Indicator math.** EMA lengths, ADX thresholds, etc. are locked by parity.

Forbidden, by guard against overfitting:
- **Per-symbol parameters.** Optuna tunes one parameter set across the universe. It does not produce per-symbol thresholds — that is parameter explosion (101 symbols × 12 params = 1,200 dims).
- **Per-regime parameters.** Optuna does not tune one set for RISK_ON and another for RISK_OFF. The Regime Agent gates the sleeve on/off; the parameters are universe-uniform inside RISK_ON.
- **Slippage/commission constants.** These are environmental truths, not knobs to dial.

## 9. Trial logging schema

Every Optuna trial writes one row to `experiments/sleeve_a/results/{run_id}/optuna_trials.parquet`:

| Column | Description |
|---|---|
| `study_id`, `fold_id`, `trial_id` | Identifiers |
| `params` (json) | The 12 parameter values |
| `n_trades` | Trade count on training |
| `train_sharpe` | Pre-friction / pre-haircut |
| `train_sharpe_after_friction` | After spread+commission |
| `train_sharpe_after_haircut` | After 50% haircut — the optimization objective |
| `train_max_dd` | Max DD on training |
| `oos_sharpe_after_haircut` | Held out — used for IS-OOS correlation analysis only, never as objective |
| `pruned` | bool |
| `prune_reason` | enum |

## 10. Compute budget

| Stage | Trials × invocations | Total |
|---|---|---|
| Walk-forward (20 folds) | 200 × 20 | 4,000 |
| CPCV (45 paths) | 100 × 45 | 4,500 |
| Total per Sleeve A study | | 8,500 |

At ~15 min per backtest invocation, 8,500 invocations × 15 min = 2,125 hours single-thread; ~70 hours with 32-way parallelism. One full Sleeve A validation run fits in ~3 days on a 32-core box, ~1 day on a 64-core box.

## 11. Open questions Charles must close

1. **Confluence default 4 vs 5.** Default 4 (the scan spec). Walk-forward picks. Confirm Optuna allowed to pick 6 or pin at {4, 5}.
2. **endpoint_required.** Novel rule. Allow Optuna to pick False? Recommendation: yes, let Optuna decide whether the rule is helpful.
3. **Triple-barrier upper range [0.40, 0.80].** Wider than legacy spec. Confirm.
4. **DTE target options.** Discrete set {45, 60, 75, 90} vs continuous [45, 90]. Discrete is safer for option chain availability. Confirm.
5. **Trial penalties.** −1.0 / −0.5 magnitudes are first-pass. Tune before launch.
6. **Per-fold prior re-fitting.** Discipline described in §6. Confirm Charles wants this in Phase 2 from day 1.
7. **SHAP attribution as a Gate?** Not currently a Gate. If Charles wants "no single feature contributes > 50% of attribution" as a constraint, that becomes a new gate to add to `009_validation_checklist.md`.
