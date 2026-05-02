# Sleeve D — Premium Collection research report

Date: 2026-05-02
Sleeve: D (Premium Collection / VRP capture)
Branch: feat/sleeve-d-research
Author: research lead (autonomous agent)
Reference: OptionsR_Sleeve_Research_Plan_v1.md §2.7

## Summary

Sleeve D is moved from skeleton-only to research-completed with a
fail-closed promotion verdict. The §2.7 viability filter pruned the
full Cartesian parameter space (11,664 rows) down to 400 viable rows,
and the local sweep against a top-25 high-IVR universe across five
walk-forward folds completed within the 50,000-job substrate cap. No
parameter row cleared all eight gates against the deterministic
synthetic backtest kernel (kernel_version 0.0.1-synthetic), so the
decision returned passed=False as required. Rerun against the real
Lumibot+ThetaData kernel scheduled for Wave C is a hard prerequisite
to clearing the gate.

## What was built

- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_d.py`
  — pure-Python research scanner with the parameter grid builder,
  static + lookup-driven universe builder, §2.7 max-drawdown carve-out
  (18% vs cross-sleeve 20%), Quarter-Kelly notional cap (1.5%) wired
  into the EV calculator, ASSIGNMENT_RISK_BPS haircut applied to the
  raw credit, and the post-sweep `check_promotion` validator.
- `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py`
  — sleeve subpackage marker.
- `libs/optionsr_compute/tests/test_sleeve_d.py` — 35 tests pinning
  the viability filter, universe builder, EV calculator (incl. the
  three rejection branches: bankroll, notional cap, win probability),
  and the promotion check (empty df, missing column, non-JSON params,
  loose-threshold pass branch). 100% line + branch coverage.
- `libs/optionsr_compute/scripts/run_sleeve_d_research.py` — local
  in-process sweep driver that emits a parquet + manifest pair under
  the configured output directory and prints the six-bullet summary.

## Parameter grid

Full Cartesian enumeration: 4 strategies × 3 IV-rank floors × 3 DTE
entries × 4 short-deltas × 3 profit-targets × 3 stop rules × 3 roll
rules × 3 regime filters = 11,664 rows.

Viable after §2.7 pruning: 400 rows. Pruning rules:

- regime_filter must be chop_only or low_trend_adx_lt_25 (no `none`)
- iv_rank_floor must be ≥ 50 (snap of §2.7 IVP ≥ 40 to discrete grid)
- short_strangle_1sigma: 45 DTE only, no full_credit stop, no 0.10
  short delta, no 0.25 profit target, no rolls
- iron_condor_10w: 30/45 DTE only, chop_only filter only, no 0.30
  short delta, no 0.10 short delta at IVR floor 50
- verticals (short_put / short_call): 21/30 DTE only; 0.30 delta only
  at the IVR-70 floor; low_trend_adx filter excluded above 0.20 delta
- full_credit stop only at IVR-70; never with 0.10 short delta
- 25% profit target only at 0.10 short delta
- 75% profit target only on strangles
- roll_at_50pct_loss only with 2x_credit stop
- roll_at_21dte never with DTE-21 entry, never with 25% PT at 45 DTE

Total cluster: 50,000 jobs (400 rows × 25 names × 5 folds), exactly
at the 50,000-job substrate cap with zero override headroom.

## Universe

Top-25 names by 30-day IV-rank percentile, fallback static list when
no live ThetaData IV-rank lookup is supplied. Order: SPY, QQQ, IWM,
DIA, EEM, EFA, TLT, GLD, SLV, USO, XLE, XLF, XLK, XLV, XBI, XOP, XLU,
XRT, SMH, TQQQ, AAPL, MSFT, NVDA, AMZN, GOOGL.

The `IVRankRow` dataclass and `build_universe` lookup path are wired
to filter on `optionable=True` and `has_corp_action_in_window=False`
and to raise when the eligible set falls below MIN_UNIVERSE_SIZE=25.

## Walk-forward folds

Five quarterly folds covering 2024-01-01 through 2025-04-01:

1. 2024-01-01 → 2024-04-01
2. 2024-04-01 → 2024-07-01
3. 2024-07-01 → 2024-10-01
4. 2024-10-01 → 2025-01-01
5. 2025-01-01 → 2025-04-01

## Eight-gate carve-out

`sleeve_d_thresholds()` returns the §2.7 carve-out: max_dd_ceiling
0.18 (vs the cross-sleeve 0.20 default). Hit-rate floor 0.50, profit
factor floor 1.20, Sharpe floor 1.0, min trades 100, 4-of-5 param
robustness, all walk-forward folds positive, regime Sharpe floor 0.0
(carved over from the cross-sleeve defaults).

## Realistic short-premium EV

`compute_short_premium_ev` enforces three pre-EV checks:

1. bankroll > 0
2. notional_at_risk / bankroll ≤ NOTIONAL_RISK_CAP (1.5%)
3. win_probability ∈ [0, 1]

The raw credit is then haircut by ASSIGNMENT_RISK_BPS (12 bps,
calibrated against the Bakshi/Kapadia 2003 VRP estimate after
retail-grade commissions and assignment fees), and the win/loss legs
are weighted by win_probability and 1 − win_probability respectively.
Quarter-Kelly sizing is applied upstream by the Risk Agent; the 1.5%
cap is the additional Volmageddon-blowup constraint from the prompt.

## Sweep result

Job count: 50,000 (50K cap, 0 override headroom).
Rows returned: 50,000 (one per (symbol, params, fold) tuple).
Kernel: 0.0.1-synthetic (deterministic, seeded by symbol+sleeve+
fold+params hash). Real Lumibot+ThetaData kernel deferred to Wave C.

Per-row aggregation grouped by `params` JSON key, per-fold returns
fed to the eight-gate validator with the §2.7 thresholds.

## Promotion decision

passed=False, n_param_rows=400, n_param_rows_passed=0/400.

Failing gate counts:

- max_drawdown: 400 / 400 rows fail (synthetic kernel emits returns
  with mean ≈ 0 and σ large enough that the rolling DD breaches the
  18% ceiling on most paths)
- param_robustness: 400 / 400 rows fail (driver does not feed
  perturbation_returns into `check_promotion` — this is intentional
  fail-closed behaviour pending the Wave C real-kernel run)
- regime_stability: 400 / 400 rows fail (driver does not feed
  regime_sharpes — same Wave C deferral)
- walk_forward_consistency: 2 / 400 rows fail (most rows pass since
  the synthetic kernel is mean-positive, but two unlucky parameter
  combinations drew negative folds)

The fail-closed return code is 1 from `run_sleeve_d_research.py`,
matching the prompt's requirement that the CLI exits non-zero when
no parameter row clears all eight gates.

Best row by failing-gate count + Sharpe tiebreak:

```
strategy:        short_strangle_1sigma
iv_rank_floor:   70
dte_entry:       45
short_delta:     0.30
profit_target:   0.75
stop:            2x_credit
roll:            none
regime_filter:   low_trend_adx_lt_25
```

## Artifacts

Local dump: `/tmp/sleeve_d_research/results.parquet` (1.67 MB,
50,000 rows) + `/tmp/sleeve_d_research/manifest.json` (3.3 KB).

S3 dump deferred (`terraform apply` of the bucket has not been run;
the cloud Modal smoke test is also pending Modal token configuration).
The artifact path that will be used once the bucket is live:
`s3://optionsr-research-artifacts/D/2026-05-02/{results.parquet,
manifest.json}`.

## What was NOT done (intentional, deferred)

- Cloud Modal sweep — needs `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET`
- S3 artifact write — `terraform apply` of the bucket is owner-only
- Real Lumibot+ThetaData kernel — wired in Wave C; current run is
  against the deterministic 0.0.1-synthetic kernel
- Perturbation-grid input to `check_promotion` — wired into the
  signature as `perturbation_returns_by_row` and tested, but the
  research driver does not yet build a perturbation grid
- Regime Sharpes input — same: wired and tested, not yet driven
- Live IV-rank lookup — `build_universe` accepts an `IVRankRow`
  sequence but the driver uses the static fallback list

## Verification commands

```bash
uv run ruff check libs/optionsr_compute/src/optionsr_compute/sleeves/ \
    libs/optionsr_compute/tests/test_sleeve_d.py
# All checks passed

uv run mypy libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_d.py
# Success: no issues found in 1 source file

uv run --project libs/optionsr_compute --extra dev pytest \
    libs/optionsr_compute/tests/test_sleeve_d.py \
    --cov=optionsr_compute.sleeves.sleeve_d --cov-report=term-missing \
    -q --override-ini='testpaths=libs/optionsr_compute/tests'
# 35 / 35 pass, 100% line + branch coverage

uv run python libs/optionsr_compute/scripts/run_sleeve_d_research.py \
    --universe-size 25 --output-dir /tmp/sleeve_d_research
# Exit code 1 (fail-closed: no row clears all eight gates against the
# synthetic kernel — expected behaviour pending Wave C)
```

## Six-bullet summary

- Built sleeve-D research module: 400-row viable grid, top-25 high-IVR
  universe, §2.7 max-DD carve-out (18%), Quarter-Kelly + 1.5% notional
  cap, ASSIGNMENT_RISK_BPS haircut wired into EV
- Substrate run: 50,000 jobs (at the cap), 50,000 result rows, all
  five walk-forward folds covered, kernel_version 0.0.1-synthetic
- Promotion decision: passed=False, 0 / 400 rows clear all eight
  gates; fail-closed exit code 1 from the driver
- Top failing gates: max_drawdown, param_robustness,
  regime_stability — all expected against the synthetic kernel
- 35 pytest cases at 100% line + branch coverage on the new
  sleeve_d.py module; ruff + mypy clean
- Real Lumibot+ThetaData kernel rerun queued for Wave C; live IV-rank
  lookup and perturbation grid wiring also deferred
