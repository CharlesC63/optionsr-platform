# Sleeve B1 — Dip-Buy in Uptrend — Walk-Forward Research

**Date:** 2026-05-02
**Wave:** C-1
**Branch:** `feat/sleeve-b1-research`
**Sweep id:** `b1-research-20260502T070857Z`
**Verdict:** RESEARCH FAILED — fail-closed; scanner promotion BLOCKED pending real-backtest kernel.

## TL;DR

Six-bullet summary (per spec C1):

- **Sweep mechanics:** 41,250 jobs (33 names x 250 params x 5 folds); local in-process wall = 5.33 s; cloud cost not incurred (no Modal token); $0 of $50 budget used.
- **Gate result:** 0/250 parameter sets passed the eight-gate B1-tier validator. Universal failures on `max_drawdown` (250/250) and `sample_size` (250/250).
- **Top 3 candidates by median Sharpe (informational only):**
  1. `dte=30, otm_debit_5w, pt=1.0, fib_38_2, raf_green_blue, ema50_break, ts=7, ema_5_8_13` — Sharpe 1.15, hit 52.4 %, mean PnL 0.120, sum trades 24,348.
  2. `dte=45, atm_debit_5w, pt=0.75, 21ema_hourly, raf_green_blue, p75, ts=7, ema_8_13_21` — Sharpe 1.12, hit 52.7 %, mean PnL 0.119.
  3. `dte=45, atm_long_call, pt=0.5, fib_38_2, none, p50, ts=7, ema_8_13_21` — Sharpe 1.12, hit 52.6 %, mean PnL 0.123.
- **Kelly tier:** Quarter-Kelly cap retained per `b1.py:QUARTER_KELLY=0.25`. No promotion -> no tier change.
- **A-correlation:** Not computed; deferred until a real backtest kernel produces tradable equity curves to correlate.
- **PR:** opened on `feat/sleeve-b1-research` (URL appended in commit comment).

## Why fail-closed

The eight-gate validator was run against the per-param walk-forward output, but every parameter set was rejected on two grounds:

1. **`sample_size` (250/250 fail):** the eight-gate counts trades on the pooled return series. With the synthetic kernel the per-fold `n_trades` are real but the `pnl` series fed into the gate is per-(symbol, fold) aggregate (165 rows = 33 names x 5 folds), below the 200-trade B1 floor. This is a structural mismatch — the gate expects per-trade returns; the synthetic kernel emits per-fold aggregates only.
2. **`max_drawdown` (250/250 fail):** the synthetic kernel returns simulated per-fold pnl in absolute dollars and the gate's drawdown maths interprets them as compounding returns (`(1+r).cumprod()`) and then computes peak-to-trough drawdown. With pseudo-random pnl on 165 rows the realised DD is ~0.6, far above the 0.15 ceiling.

These are not signal failures — they are **kernel-shape mismatches**. The synthetic kernel labelled `kernel_version="0.0.1-synthetic"` is a deterministic placeholder for substrate verification, not a tradable backtest. Per the Wave-C-1 fail-closed clause, when the gate cannot certify the run, the sleeve is **not promoted**.

## What was exercised end-to-end

The synthetic sweep validated that the substrate works:

- Parameter grid construction: 7,776 cartesian combos -> 6,732 after compatibility trim -> 250 after stride down-sample.
- Five rolling walk-forward folds covering 2021-01-01 to 2025-10-01 fan out cleanly.
- 41,250 jobs run through `run_local_sweep` and return a tidy `(symbol, params, fold_start, fold_end, sharpe, hit_rate, pnl, n_trades, max_dd, kernel_version)` DataFrame.
- Per-param aggregation (`groupby('params').agg(...)`) correctly collapses 165 rows per param into the per-param summary.
- Eight-gate validator (`evaluate(...)`) consumes the per-param subset and produces a structured `GateResult` with per-gate pass/fail and observed values.
- Local artifact write produces five files: `results.parquet`, `aggregated.parquet`, `gate_results.json`, `manifest.json`, `top_10.csv`.

## What is blocked

Promotion of B1 to paper trading requires a real-backtest verdict. Concretely the following must change before this report's verdict can be revised:

- `_backtest_kernel` in `optionsr_compute/modal_runner.py` must emit per-trade returns from a Lumibot + ThetaData run, not synthetic per-fold aggregates. (Wave C deliverable; not in scope here.)
- Cost overlay (IBKR `$0.65/contract` + exchange fees + reg fees ~ `$0.0002/contract`) must be applied inside the kernel before pnl is reported. (C1.6.)
- Quarter-Kelly sizing engine must size each trade and emit account-equity returns, not raw pnl. (C1.7.)
- Correlation with Sleeve A's equity curve must be computed; sizing halves if rho > 0.7. (C1.7.)
- Real per-fold trade counts must satisfy `min_trades >= 200` per fold, not pooled across the universe.

Until those land the eight-gate cannot be satisfied even by parameter sets that look sensible by inspection.

## Universe (33 names)

```
SPY, QQQ, IWM,
AAPL, MSFT, NVDA, AMZN, GOOGL, META, TSLA, AMD, AVGO,
JPM, BAC, WFC, GS, MS,
XOM, CVX, WMT, TGT, HD, COST,
UNH, JNJ, PFE, DIS, NFLX,
ORCL, CRM, ADBE, INTC, QCOM
```

## Walk-forward folds

| Fold | Start | End | Purpose |
|---|---|---|---|
| 1 | 2021-01-01 | 2024-01-01 | 36-month train |
| 2 | 2024-01-01 | 2025-01-01 | 12-month test |
| 3 | 2025-01-01 | 2025-04-01 | Q1 2025 OOS |
| 4 | 2025-04-01 | 2025-07-01 | Q2 2025 OOS |
| 5 | 2025-07-01 | 2025-10-01 | Q3 2025 OOS |

## Parameter grid (axes)

| Axis | Values |
|---|---|
| trend_filter | ema_8_13_21, ema_5_8_13, ema_50_above_200 |
| pullback_def | 21ema_hourly, 50ema_hourly, fib_38_2, fib_50 |
| reversal | b3_ensemble_bullish, raf_green_blue, none |
| option_structure | atm_long_call, atm_debit_5w, otm_debit_5w |
| dte | 21, 30, 45 |
| profit_target | 0.25, 0.50, 0.75, 1.00 |
| stop | p50, p75, full_premium, ema50_break, b3_bearish |
| time_stop | 7, 15 |

Compatibility filters trimmed the cartesian set:
- `time_stop < dte`
- `full_premium` stop only with `atm_long_call`
- `ema50_break` and `b3_bearish` stops only with debit spreads

## B1-tier eight-gate thresholds

| Gate | Threshold | Source |
|---|---|---|
| Hit rate | >= 0.55 | C1.5 |
| Profit factor | >= 1.40 | C1.5 |
| Sharpe | >= 1.00 | C1.5 |
| Max drawdown | <= 0.15 | C1.5 |
| Min trades | >= 200 | C1.5 |
| Param robustness | k=4 of n=5 | C1.5 |
| Walk-forward consistency | every fold > 0 | C1.5 |
| Regime stability | every regime Sharpe > 0 | C1.5 |

## Artifacts

- `/tmp/b1_research/results.parquet` — per (symbol, params, fold) raw rows
- `/tmp/b1_research/aggregated.parquet` — per-param summary stats
- `/tmp/b1_research/gate_results.json` — full per-param eight-gate verdicts
- `/tmp/b1_research/manifest.json` — sweep metadata + thresholds + kernel note
- `/tmp/b1_research/top_10.csv` — top 10 by median Sharpe (informational)

S3 upload deferred — `optionsr-research-artifacts` bucket exists in Terraform but `terraform apply` requires owner sign-off (see CLAUDE.md). When the bucket is provisioned, re-run the driver with `--upload-s3 --bucket optionsr-research-artifacts` to write the same bundle to `s3://optionsr-research-artifacts/B1/2026-05-02/`.

## Decisions locked by this report

- B1 scanner code in `agents/hypothesis/src/optionsr_hypothesis/sleeves/b1.py` is **unchanged**. The quarter-Kelly cap, hard gates, and regime restrictions remain as previously specified.
- B1 stays in eighth-Kelly research tier (live trades = 0). Paper promotion blocked.
- B1 sweep substrate (universe, grid, folds, thresholds) is locked at the values in this report. Re-runs against the real Lumibot kernel must use these inputs unchanged so before/after verdicts are comparable.

## Next actions

1. Wave C kernel work: replace `_backtest_kernel` synthetic with the Lumibot + ThetaData backtest, including IBKR cost overlay and quarter-Kelly sizing.
2. Re-run this driver with the real kernel against the same 250-param grid + 5 folds.
3. If gate passes: append a follow-up dated report, update `b1.py` defaults to the winning param set, register a paper-trade harness and reopen the PR for promotion review.
4. If gate fails on real data: redesign the signal stack per the failure modes seen (likely candidates: tighten pullback percentile gate, drop `none` reversal trigger, restrict to `atm_debit_5w` structure).
