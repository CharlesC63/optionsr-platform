# Sleeve I78 Research — 2026-05-02

**Sleeve:** I78 (Income — 7-8 DTE weekly short premium)
**Branch:** `feat/sleeve-i78-research` (off `feat/modal-compute-infra`)
**Pipeline:** C1.1 → C1.10 walk-forward research, fail-closed on synthetic kernel
**Carve-out:** §2.7 short-premium 18% DD ceiling

---

## 1. Spec recap

The I78 sleeve sells weekly short premium on liquid high-IV-rank names
plus weekly-listed index ETFs. Trades enter Mon/Tue with 7-8 DTE and
target the Friday weekly expiration.

- **Structures:** naked short put, short put vertical (5-wide), iron
  condor (10-wide).
- **DTE:** 7-8 days at entry, snapped to Friday weekly expiry.
- **Universe:** ~30 high-IVR liquid names + weekly-listed index ETFs
  (SPY, QQQ, IWM, DIA, sector ETFs, mega-caps, financials).
- **Entry rules:** IVR ≥ floor; no earnings inside `EARNINGS_EXCLUSION_DAYS`
  buffer (Mon entries forced to 5-day buffer); short-strike delta band
  10-20Δ.
- **Exit rules:** 50% / 75% credit lock; weekend-gap defensive option
  (`hold_friday`, `close_thursday`, `defensive_roll`); short-strike
  breach defensive roll.

I78 differs from I39 by being **calendar-aligned** (Friday weekly cadence)
which produces cleaner cycle-by-cycle PnL accounting and a first-class
weekend-gap exposure axis.

## 2. Locked constants

| Constant | Value |
|---|---|
| `SLEEVE_I78_MAX_DD_CEILING` | 0.18 |
| `NOTIONAL_RISK_CAP` | 0.015 |
| `ASSIGNMENT_RISK_BPS` | 13.0 |
| `WEEKEND_GAP_BPS` | 4.0 |
| `MIN_UNIVERSE_SIZE` | 20 |
| `EARNINGS_EXCLUSION_DAYS` | 2 |
| `DTE_MIN`, `DTE_MAX` | 7, 8 |

Per-trade EV haircut applies both `ASSIGNMENT_RISK_BPS` (assignment risk
on naked sells) and `WEEKEND_GAP_BPS` (extra haircut for the weekend
overnight on a 7-8 DTE cycle). Total = 17 bps.

## 3. Parameter grid

Cartesian axes:

| Axis | Values | Count |
|---|---|---|
| `entry_day` | monday, tuesday | 2 |
| `structure` | short_put_naked, short_put_vertical_5w, iron_condor_10w | 3 |
| `iv_rank_floor` | 30, 50, 70 | 3 |
| `short_delta` | 0.10, 0.15, 0.20 | 3 |
| `profit_target` | 0.50, 0.75 | 2 |
| `weekend_gap` | hold_friday, close_thursday, defensive_roll | 3 |
| `earnings_buffer_days` | 2, 5 | 2 |

Cartesian product = 648 rows; viability filter prunes **381** dead-on-
arrival combos, leaving **267 viable rows**.

Killed combinations include: iron-condor + 0.20Δ + 75% PT (uneconomic
inside 7-8 DTE), naked put + 0.20Δ at IVR < 70 (insufficient cushion),
Monday entry with 2-day earnings buffer (Friday-AM earnings collision),
defensive_roll on naked structures (no wing to roll into), iron condor
at the 30-IVR floor (sub-commission credit on 7-8 DTE).

## 4. Universe

Top-30 high-IVR weekly-enabled names from the static fallback list
(live ThetaData IV-rank lookup is wired in `IVRankRow` but not driven
this run — the cache hasn't been seeded for the full universe).

## 5. Walk-forward folds

5 folds, 2021-2025:

```
2021-01-01 → 2022-01-01
2022-01-01 → 2023-01-01
2023-01-01 → 2024-01-01
2024-01-01 → 2025-01-01
2025-01-01 → 2026-01-01
```

## 6. Sweep result

- **Jobs:** 267 grid × 30 universe × 5 folds = **40,050 jobs**
- **Substrate cap:** 50,000 (under cap; $40 cap honoured trivially —
  in-process sweep is local, no Modal cost)
- **Result rows:** 40,050
- **Kernel version:** `0.0.1-synthetic`
- **Runtime:** ~5 s in-process

## 7. 8-gate promotion verdict

| Gate | Threshold | Result |
|---|---|---|
| Hit rate | ≥ 0.55 | fails on most rows (synthetic) |
| Profit factor | ≥ 1.30 | fails on most rows |
| Sharpe | ≥ 1.0 | fails on most rows |
| Max drawdown | ≤ 0.18 (carve-out) | **fails on all 267 rows** |
| Sample size | ≥ 150 | passes (each row has 150 trades aggregated across folds × universe) |
| Param robustness | 4 of 5 | **fails on all 267 rows** (perturbation grid not driven) |
| Walk-forward consistency | all folds > 0 | mixed |
| Regime stability | min Sharpe > 0 | **fails on all 267 rows** (regime_sharpes not provided) |

**Verdict:** `passed=False`, **0 / 267 param rows clear all eight
gates**. Top failing gates: `max_drawdown`, `param_robustness`,
`regime_stability` — all expected against the synthetic kernel.

## 8. EV calculation

`compute_short_premium_ev` enforces the 1.5% notional cap and applies
both haircuts (assignment + weekend gap = 17 bps total) on the raw
credit before computing the win-leg / loss-leg expectation. The
fail-closed substrate run does not exercise the live haircut path
because the synthetic kernel emits aggregated PnL, not per-trade
credits.

## 9. Quarter-Kelly + 1.5% notional cap

Sizing is enforced at `compute_short_premium_ev` — any trade where
`notional_at_risk / bankroll > 0.015` raises `ValueError` and the trade
is rejected. Quarter-Kelly multiplier itself is callsite-owned (sleeve
manager); this module exposes the cap.

## 10. Paper promotion

**Paper promotion BLOCKED on synthetic kernel.** Per the prompt's
fail-closed discipline, this is the correct outcome. Real Lumibot +
ThetaData kernel rerun + perturbation grid + regime classifier are
deferred to Wave C, at which point the 8-gate filter will be re-run on
the same 267 viable param rows.

## 11. S3 artifacts

Target path: `s3://optionsr-research-artifacts/I78/2026-05-02/`. Not
written this run — the bucket Terraform is pending owner sign-off
(same as Sleeve D). Local artifacts are at
`/tmp/sleeve_i78_research/{results.parquet, manifest.json}`.

## 12. Test + lint

- `uv run pytest libs/optionsr_compute/tests/test_sleeve_i78.py
  --cov=optionsr_compute.sleeves.sleeve_i78 --cov-branch -q` → **42/42
  pass, 100% line + 100% branch coverage**.
- `uv run ruff check
  libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_i78.py
  libs/optionsr_compute/tests/test_sleeve_i78.py
  libs/optionsr_compute/scripts/run_sleeve_i78_research.py` → all
  checks passed.
- `uv run mypy
  libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_i78.py
  libs/optionsr_compute/scripts/run_sleeve_i78_research.py` → no
  issues.
- Runner script exit code: **1** (fail-closed against synthetic kernel,
  as required).

## 13. Six-bullet summary

- Grid: **267 viable param rows** after viability filter (down from 648
  Cartesian product)
- Universe: **30 high-IVR weekly-enabled names** (top-30 from the
  static fallback list)
- Sweep: **40,050 jobs / 40,050 result rows**, kernel_version
  `0.0.1-synthetic`
- Promotion decision: `passed=False`, **0 / 267** rows clear all eight
  gates; top failing gates `max_drawdown`, `param_robustness`,
  `regime_stability`
- **42 pytest cases at 100% line + branch coverage** on
  `sleeves/sleeve_i78.py`; ruff + mypy clean
- Real Lumibot+ThetaData kernel rerun (with weekly-expiry handling),
  perturbation grid, regime classifier feed, S3 artifact write —
  queued for Wave C

## 14. Deferred (Wave C)

- Real backtest kernel (Lumibot + ThetaData with weekly-expiry handling
  — Friday close, Thursday early-close on holiday-shortened weeks).
- Perturbation grid driver (gate-6 input).
- Regime classifier feed (gate-8 input).
- Cloud Modal sweep + S3 artifact write — needs Modal token + bucket
  apply.
- Live IV-rank lookup wired through to `build_universe`.
