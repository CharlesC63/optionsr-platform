# Sleeve I39 — Income (3-9 DTE Short Premium) Research Report

**Date:** 2026-05-02
**Branch:** `feat/sleeve-i39-research` (off `feat/modal-compute-infra`)
**Pipeline:** Master Roadmap v3 §C1.1 → §C1.10 (full)
**Verdict:** **FAIL-CLOSED** — 0 / 239 param rows clear all eight gates; promotion BLOCKED. Correct outcome on the synthetic kernel.

## Specification

Sleeve I39 trades short-DTE (3-9 days at entry) defined-risk and naked-with-stop short-premium structures on a curated, high-IV-rank, high-liquidity universe. The sleeve sits between the 0DTE intraday bucket and the 30-45 DTE D sleeve, capturing the gamma-heavy short tail where theta-per-unit-time is steepest and a single breach can wipe several trades' worth of credit.

* **Strategies:** `short_put_3w` (defined by stop_at_2x_credit or stop_at_short_strike), `short_put_vertical_3w`, `iron_condor_5w`
* **DTE band:** 3, 5, 7, 9 at entry
* **Short delta band:** 0.10, 0.15, 0.20 (naked legs capped at 0.15)
* **Profit-take:** 0.25, 0.50, 0.75 of credit (0.75 reserved for iron condor)
* **Defensive trigger:** stop_at_short_strike, stop_at_2x_credit, roll_at_breach (vertical only)
* **Earnings exclusion:** 1, 2, or 3-day buffer around earnings (drops names whose earnings fall inside `[T_entry, T_entry + DTE + buffer]`)
* **IV rank floor:** 60 or 80 (40 was killed across the board — premium-seller edge requires elevated IVR to overcome bid-ask + slip in the 3-9 DTE band)

## Sweep configuration

| Parameter | Value |
|---|---|
| Grid size (post-viability) | **239** rows (target ~240) |
| Universe size | 30 names (5 index ETFs + 10 sector ETFs + 15 mega-cap singles) |
| Walk-forward folds | 5 rolling windows 2021-01 → 2025-12 |
| Total jobs | **35,850** (under 50K cap; under $40 budget at $0.001/job) |
| Linear cost | ~ $35.85 |
| Wall time | ~ 4.6 s (synthetic kernel, in-process fallback) |
| Kernel version | `0.0.1-synthetic` |

The full Cartesian product (3 × 3 × 4 × 3 × 3 × 3 × 3 = 2,916) was pruned to 239 viable rows by the §C1.2 viability filter. Pruning logic centres on:

* `iv_rank_floor == 40` killed everywhere — too thin for short-DTE
* Iron condor disallowed at DTE 3 (wings unpriceable)
* Naked short put + 0.20 delta or `roll_at_breach` killed (canonical short-DTE blowup mode)
* 9 DTE + 25% profit target — closes too early, theta path wasted
* `earnings_buffer == 1` killed for DTE ≥ 7 (holding window straddles earnings)
* 25% PT only allowed at the cheapest 0.10 delta
* 75% PT only allowed on iron condor (richer credit)

## Locked constants (frozen for post-Wave-G real-kernel re-sweep)

```
SLEEVE_I39_MAX_DD_CEILING       = 0.18    # §2.7 short-premium carve-out
NOTIONAL_RISK_CAP               = 0.015   # 1.5% per-name (mirrors Sleeve D)
ASSIGNMENT_RISK_BPS             = 15.0    # higher than D — short-DTE pin/early-exercise
MIN_UNIVERSE_SIZE               = 20
DEFAULT_UNIVERSE_SIZE           = 30
EARNINGS_EXCLUSION_DAYS         = 2
HIT_RATE_FLOOR                  = 0.55    # premium-seller floor (vs 0.50 default)
PROFIT_FACTOR_FLOOR             = 1.30    # vs 1.20 default
MIN_TRADES_FLOOR                = 150     # vs 100 default
SHARPE_FLOOR                    = 1.00    # roadmap default
T_STAT_FLOOR                    = 2.00    # roadmap default
OOS_IS_RATIO_FLOOR              = 0.70    # roadmap default
EV_FLOOR                        = 0.00    # net of ASSIGNMENT_RISK_BPS + slip
```

## Verdict — fail-closed

| Metric | Value |
|---|---|
| Parameter rows evaluated | 239 |
| Parameter rows passing all 8 gates | **0** |
| Top failing gates | `max_drawdown` (239 / 239), `param_robustness` (239 / 239), `regime_stability` (239 / 239) |

This is the correct verdict on the synthetic substrate. The synthetic kernel produces flat per-trade P&L with no regime variation, so by construction:

* `max_drawdown` evaluates against a degenerate cumulative path
* `param_robustness` and `regime_stability` rely on inputs the synthetic sweep does not generate

Tuning gates downward to chase a passing row would violate §C1.5 fail-closed discipline. The locked constants above remain frozen until a real Lumibot+ThetaData kernel is wired (post-Wave-G).

## Files added

* `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_i39.py` (161 statements, 64 branches, 100% line + branch coverage, ruff clean)
* `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py` (package marker)
* `libs/optionsr_compute/scripts/run_sleeve_i39_research.py` (walk-forward driver wired to `optionsr_compute.modal_runner`)
* `libs/optionsr_compute/tests/test_sleeve_i39.py` (50 tests, full viability-filter and EV branch coverage)
* `optionsr_logs/sleeve_i39_research_2026-05-02.md` (this file)

## Action carried forward

* **Real-kernel re-sweep** — required post-Wave-G when Lumibot+ThetaData kernel replaces the synthetic. Driver supports the `optionsr_compute.cli sweep --sleeve I39` cloud path with `--upload-s3` mirroring to `s3://optionsr-research-artifacts/I39/2026-05-02/` once Modal credentials and the bucket are live.
* **Do NOT modify locked constants.** The §2.7 carve-out (DD≤18%, premium-seller hit-rate floor of 55%, PF floor 1.30, min trades 150) is the binding promotion contract.
* **Paper promotion BLOCKED** on synthetic — verdict logged, no override.

## Naming overlap note

A separate hypothesis-scanner module at `agents/hypothesis/src/optionsr_hypothesis/sleeves/i39.py` defines I39 as a **39-minute intraday index-ETF scalper** under Sleeve Plan v1. The C1 research module shipped here implements the **Income (3-9 DTE short premium)** specification per the research brief. The two cover distinct stack levels and live in different paths. No collision.
