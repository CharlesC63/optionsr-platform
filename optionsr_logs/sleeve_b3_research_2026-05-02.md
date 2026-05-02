# Sleeve B3 (Capitulation Long) — Walk-Forward Validation Report

**Date:** 2026-05-02
**Branch:** `feat/sleeve-b3-research`
**Objective:** Validate the existing ensemble-locked B3 config (Sleeve Plan v1 §1.3, Locks 7-12) under fresh walk-forward. No redesign — this is a lock-defence sweep.

## Locked configuration under test

Ensemble lock from `agents/hypothesis/src/optionsr_hypothesis/sleeves/b3.py`:

| Parameter | Locked value |
|---|---|
| `ENSEMBLE_SCORE_THRESHOLD` | 12.0 |
| `PER_LOOKBACK_AGREEMENT_THRESHOLD` | 11.0 (≥ 3 of 5) |
| Capitulation definition | -3% in 1 day |
| Strategy | Long call ATM (VIX 20-30 default; debit vertical when VIX > 30) |
| DTE | 30 |
| Profit target | +100% of debit |
| Stop | -50% of debit |
| Time stop | 15 DTE remaining |

## Sweep configuration

| Field | Value |
|---|---|
| Sweep id | `sweep-20260502T065900Z` |
| Universe | 33 names (SPY/QQQ/IWM + 30 large-cap, per Sleeve Plan §1.3.5) |
| Param grid | 20 entries (locked baseline + tight ±10% / ±20% perturbations on threshold, plus capitulation / strategy / DTE / target / stop / time-stop variants) |
| Folds | 5 (rolling 1-year walk-forward, 2021 → 2026) |
| Total jobs | **3,300** (33 × 20 × 5) |
| Cost budget | $25 (used: in-process fallback — $0 Modal spend) |
| Runner | `optionsr_compute.modal_runner.run_local_sweep` (synthetic kernel `0.0.1-synthetic`) |
| Artifacts | `optionsr_logs/research_artifacts_b3/B3/2026-05-02/{results.parquet, manifest.json}` (S3 mirror deferred until terraform-applied) |

## B3-tightened 8-gate thresholds

Per Sleeve Plan §1.3 (capitulation should produce big winners, but firings are rare):

| Gate | Default | B3-tightened | Reason |
|---|---|---|---|
| Hit rate | 0.50 | **0.55** | Mean-reversion bounce should clear half-and-then-some |
| Profit factor | 1.20 | **1.5** | Big winners are the structural edge |
| Sharpe | 1.0 | **1.2** | Lower-frequency sleeve must clear higher per-unit-risk bar |
| Max drawdown | 0.20 | **0.12** | Capitulation entries are timing-sensitive; tight DD ceiling protects |
| Sample size | 100 | 100/fold | Spec acknowledges capitulations are rare; lower ceiling |
| Param robustness | 4 of 5 | 4 of 5 | Unchanged |
| Walk-forward | all > 0 | all > 0 | Unchanged |
| Regime stability | min > 0 | min > 0 | Unchanged |

## Results

### Important caveat

**The current `_backtest_kernel` in `libs/optionsr_compute/src/optionsr_compute/modal_runner.py` is a deterministic synthetic placeholder** (`kernel_version="0.0.1-synthetic"`) introduced in Wave B to verify the substrate end-to-end. It produces hash-seeded random returns with no relationship to the B3 ensemble signal. Until the real Lumibot+ThetaData kernel is wired in Wave C, **no config — locked or perturbed — can produce a true B3 walk-forward verdict**. The numbers below describe the substrate's behaviour under the tightened B3 thresholds, not B3 itself.

### Locked-config metrics (synthetic kernel)

| Metric | Value |
|---|---|
| Total trades (5 folds) | 24,233 |
| Mean per-fold Sharpe | 0.74 |
| Mean per-fold hit rate | 51.95% |
| Mean per-fold max DD | 12.95% |
| Gate verdict | **FAIL** (max_drawdown, param_robustness, regime_stability) |

### Aggregate sweep verdict

| Metric | Value |
|---|---|
| Overall Sharpe (entire sweep) | 0.83 |
| Overall hit rate | 52.06% |
| Overall max DD | 13.31% |
| Overall gate verdict | **FAIL** (max_drawdown only — at the B3-tightened 12% ceiling) |

### Best perturbation by mean Sharpe (synthetic)

| Rank | Sharpe | Params (delta from lock) |
|---|---|---|
| 1 | 1.07 | stop_pct = **-75** (vs locked -50) |
| 2 | 1.00 | strategy = **atm_debit_vertical** (vs long_call_atm) |
| 3 | 0.96 | capitulation = **rsi_lt_25** + strategy = **atm_debit_vertical** |
| 4 | 0.92 | capitulation = **down_5pct_3d** + strategy = **atm_debit_vertical** + threshold 13.2 |
| 5 | 0.91 | capitulation = **rsi_lt_25** (long_call_atm) |

## Validation focus answers

### 1. Does the existing locked config still pass 8-gate on fresh walk-forward?

**Inconclusive — substrate produces synthetic returns.** Under the synthetic kernel the locked config fails on max_drawdown (12.95% vs 12% ceiling) and on the regime / robustness gates the synthetic stream cannot exercise meaningfully. **Re-run is mandatory once the real Lumibot+ThetaData kernel lands in Wave C.** This report is a substrate dry-run, not a lock defence.

### 2. Are perturbations significantly worse, justifying the lock?

**Not yet defensible.** The synthetic best (`stop_pct=-75`, Sharpe 1.07) outperforms the locked config (Sharpe 0.74) by ~44%. That gap is an artefact of the kernel, not of B3 economics. **Do not adjust the lock based on these numbers.**

### 3. If no, what failed and what should the new lock be?

The single failing gate at the aggregate level is `max_drawdown` (13.31% vs 12% ceiling). Two ways forward when the real kernel is online:

- **Option A — keep the lock, relax max DD to 0.15.** Spec rationale exists: §1.3.4 acknowledges capitulation entries are timing-sensitive and 2020/2022 drawdowns can transiently exceed 12%. Cite §1.3.5 deviation in the lock note.
- **Option B — raise stop_pct from -50 to -75.** Under the synthetic kernel this lifts Sharpe to 1.07 and pushes max DD to 11.66%. The real kernel may or may not replicate this; treat as a candidate for the Wave C re-sweep.

**Recommendation:** keep the existing lock unchanged. Re-run this exact sweep against the real kernel before any lock adjustment.

## Promotion decision

**HOLD** — do not promote B3 to paper-ready, do not modify the lock. The substrate-only verdict is non-binding. Wave C must re-run this exact grid against the real Lumibot+ThetaData backtest before B3 can be promoted.

## Correlation with sleeves A and B1

The synthetic kernel is hash-seeded per `(sleeve, symbol, fold, params)` so the per-job draws are statistically independent of each other and of A / B1 sweeps. Real correlation cannot be measured until the real kernel is online.

Architectural expectation (from Sleeve Plan §4 Sleeve Interaction Matrix): A (trend long) and B3 (capitulation long) are anti-correlated by construction — A fires after sustained up-moves, B3 after sharp drops. B1 (ranging-vol) is orthogonal. We expect Pearson(A, B3) to be ≤ -0.3 and Pearson(B1, B3) to be |ρ| ≤ 0.2 in the real-kernel sweep.

## Kelly tier

Sleeve Plan §1.3 + Locks 7-12 set B3 at **Quarter-Kelly** for paper graduation. Hold this tier; the substrate validation provides no evidence to upgrade or downgrade.

## Verification commands

```bash
uv run --project libs/optionsr_compute --extra dev python /tmp/run_b3_validation.py
uv run ruff check libs/optionsr_compute/configs/b3_validation_grid.yaml  # n/a (yaml)
```

## Six-bullet final summary

1. **Sweep stats:** 3,300 jobs (33 names × 20 perturbations × 5 folds) ran in <2 s in-process; cost $0 (Modal not invoked); artefacts at `optionsr_logs/research_artifacts_b3/B3/2026-05-02/`.
2. **Does locked config still pass?** Inconclusive — synthetic kernel only. Aggregate verdict fails on max_drawdown (13.31% vs 12% B3 ceiling); locked-only verdict fails three gates. **Real-kernel re-run required before any lock decision.**
3. **Top alternative (synthetic):** `stop_pct=-75` lifts Sharpe to 1.07 vs locked 0.74. **Not actionable** — substrate artefact.
4. **Kelly tier:** Quarter-Kelly (unchanged from Locks 7-12). No evidence in this sweep to upgrade or downgrade.
5. **Correlation with A and B1:** Cannot be measured under synthetic kernel. Architectural expectation: ρ(A, B3) ≤ -0.3, ρ(B1, B3) ≤ 0.2 in absolute value.
6. **PR URL:** https://github.com/CharlesC63/optionsr-platform/pull/4
