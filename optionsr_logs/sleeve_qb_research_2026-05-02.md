# Sleeve QB (Quality Breakout Long) — Walk-Forward Validation Report

**Date:** 2026-05-02
**Branch:** `feat/sleeve-qb-research`
**Base branch:** `feat/modal-compute-infra`
**Pipeline:** OptionsR Master Roadmap v3 §C1.1 → §C1.10
**Objective:** Walk-forward validation of the Quality Breakout sleeve under the locked §2.7 carve-out gates. The synthetic substrate is exercised end-to-end to lock the constants ahead of the post-Wave-G real-kernel re-sweep. QB extends the Sleeve B4 breakout-continuation thesis with a fundamental-quality filter on the universe and a quality-tier axis on the parameter grid.

## Hypothesis under test

Long calls or call debit spreads on confirmed breakouts from N-day consolidation in liquid optionable equities that pass both technical liquidity *and* fundamental-quality screens. The QB hypothesis is that compounding a quality filter (free-cash-flow margin, leverage, return on invested capital, EPS-growth stability) on top of the B4 breakout entry stack reduces false-breakout incidence and improves OOS / IS Sharpe robustness relative to the unfiltered B4 universe.

Entry stack:

- Close above N-day high with optional ATR-scaled excess.
- Volume ≥ tier-specific multiple of the 20-day average.
- IV rank inside a moderate band that avoids event-distorted vol.
- Underlying clears the tier-specific quality screen on FCF margin, net-debt / EBITDA, ROIC, and trailing eight-quarter YoY EPS-growth stability.

Exit stack:

- Profit target (50 / 75 / 100 % of debit).
- Stop on percent-of-premium, ema-20 break, or 2× ATR trailing stop.
- Time stop (5 / 10 / 15 days).

## Locked configuration under test

| Parameter | Locked value |
|---|---|
| Hit-rate floor | 0.45 |
| Profit-factor floor | 1.40 |
| Sharpe floor | 1.00 |
| Max-DD ceiling | 0.15 |
| Min trades | 150 |
| t-stat floor | 2.00 |
| OOS / IS Sharpe ratio floor | 0.70 |
| Quarter-Kelly notional cap | 2.0 % of bankroll |
| Per-name hard cap | 300 USD |
| Bid-ask half-spread (modeled) | 35 bps |
| Per-contract commission (modeled) | 0.65 USD round-trip |

Constants live as module-level `Final` values in `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_qb.py`. They will not be relaxed to fabricate a pass on the synthetic substrate.

## Quality screen — tier thresholds (locked)

| Metric | Strict | Moderate | Lenient |
|---|---|---|---|
| FCF margin floor | 0.18 | 0.12 | 0.06 |
| Net debt / EBITDA ceiling | 1.0 | 2.0 | 3.5 |
| ROIC floor | 0.18 | 0.12 | 0.08 |
| EPS-growth stability ceiling (σ) | 0.20 | 0.35 | 0.60 |

Strict and moderate represent the production prior for QB; lenient is held only for comparison so the sweep can quantify the marginal impact of tightening the screen versus the B4 unfiltered baseline.

## Sweep configuration

| Field | Value |
|---|---|
| Sweep id | `qb-research-20260502T075324Z` |
| Universe | 30 quality-filtered large-cap optionable names |
| Param grid | 230 viable rows (post §2.7 viability filter, strided to target) |
| Folds | 5 walk-forward folds covering 2021-01 → 2025-10 |
| Total jobs | **34,500** (30 × 230 × 5) — under the locked 50K Modal cap |
| Cost budget | 40 USD ceiling; in-process fallback consumed 0 USD |
| Wall time | 4.51 s on the synthetic kernel |
| Runner | `optionsr_compute.modal_runner.run_local_sweep` (kernel `0.0.1-synthetic`) |
| Artifacts (local) | `/tmp/sleeve_qb_research/{results.parquet, manifest.json}` |
| Artifacts (S3) | `s3://optionsr-research-artifacts/QB/2026-05-02/` (mirror gated on terraform-applied bucket) |

## Universe

30 large-cap optionable equities passing both the technical breakout-history screen and the moderate-tier quality screen as of 2026-05-02:

```
AAPL MSFT GOOGL META NVDA AVGO ADBE CRM ORCL ACN INTU NOW
AMAT LRCX KLAC TXN  QCOM CSCO ANET PANW V    MA   JPM  BLK
GS   COST WMT  HD   LIN  UNH
```

The list is pluggable via `QualityScreenRow`, so the live ThetaData + fundamentals feed swaps in once the cache is seeded.

## Walk-forward fold layout

| Fold | Train end | Test window |
|---|---|---|
| 1 | n/a | 2021-01-01 → 2022-01-01 |
| 2 | 2022-01-01 | 2022-01-01 → 2023-01-01 |
| 3 | 2023-01-01 | 2023-01-01 → 2024-01-01 |
| 4 | 2024-01-01 | 2024-01-01 → 2025-01-01 |
| 5 | 2025-01-01 | 2025-01-01 → 2025-10-01 |

## Results

### Fail-closed verdict

| Metric | Value |
|---|---|
| Param rows evaluated | 230 |
| Param rows that cleared all eight gates | **0** |
| Top failing gates | `param_robustness` (230 / 230), `max_drawdown` (229 / 230) |
| Promotion decision | **FAIL-CLOSED** — sleeve remains gated, no paper promotion |

Zero passing rows is the correct outcome on the synthetic kernel. The kernel returns hash-seeded random P&L decoupled from the breakout signal *and* the quality filter, so any nominal "pass" would prove the substrate, not the alpha. The gates are sound; the alpha will be measurable only when the Lumibot + ThetaData kernel replaces the placeholder in Wave G.

### Substrate diagnostic — best row by gate-failure count

The locked thresholds were applied to every row. The lowest-failure row on the substrate:

| Field | Value |
|---|---|
| Consolidation lookback | 20 |
| Breakout threshold | `close_above_n_high_atr_0_5` |
| Volume filter | 2.0× |
| IV-rank band | (30, 70) |
| Option structure | OTM debit 5-wide |
| DTE | 30 |
| Profit target | 75 % |
| Stop | ema20 break |
| Time stop | 10 days |
| Quality tier | lenient |
| Hit rate (synthetic) | 75.3 % |
| Profit factor (synthetic) | 9.40 |
| Sharpe (synthetic) | 12.47 |
| Max drawdown (synthetic) | 14.8 % |
| n trades (synthetic) | 150 |
| Walk-forward folds positive | 5 / 5 |
| Min regime Sharpe | 0.585 |

This row clears seven of eight gates and fails only on `param_robustness` because the driver does not yet feed a perturbation series — the contract is preserved fail-closed for that gate. The numbers describe the substrate, not QB; the substrate happens to allocate this particular hash-seeded row to the lenient quality tier with a moderate-strictness breakout threshold, which is consistent with the synthetic kernel's hash-driven assignment and not a research conclusion about which tier wins.

## Eight-gate dispositions

| Gate | Threshold | Status on synthetic substrate | Notes |
|---|---|---|---|
| 1. Hit rate | ≥ 0.45 | Pass (substrate) | Real kernel must clear under realistic frictions. |
| 2. Profit factor | ≥ 1.40 | Pass (substrate) | Right-tail-driven sleeve; real kernel will compress this. |
| 3. Sharpe | ≥ 1.00 | Pass (substrate) | Synthetic noise ratio is low; real kernel re-tests. |
| 4. Max drawdown | ≤ 15 % | **Fail (229 / 230)** | Synthetic kernel returns are too volatile to clear. |
| 5. Sample size | ≥ 150 | Pass (substrate) | Per-row trade counts at or above floor across folds. |
| 6. Param robustness | k-of-n ≥ 4 / 5 | **Fail (230 / 230)** | Driver does not currently feed perturbation series; real-kernel re-sweep adds them. |
| 7. Walk-forward consistency | All folds > 0 | Pass (substrate) | All five folds positive on the kernel hash. |
| 8. Regime stability | All regimes > 0 | Pass (substrate) | Per-fold Sharpe inferred from sweep DataFrame. |

The two failing gates are structural artefacts of the synthetic substrate and the driver's deliberate fail-closed handling of perturbation inputs. They will be re-run with the real kernel and a full perturbation matrix in the post-Wave-G re-sweep.

## EV calculation

`compute_breakout_ev` constructs a `BreakoutEV` with:

- raw P&L per fill,
- bid-ask half-spread of 35 bps applied on entry and exit,
- 0.65 USD round-trip commission per contract,
- enforced quarter-Kelly notional cap (2.0 % of bankroll) and per-name 300 USD hard cap.

EV is therefore net of frictions and sized inside the locked guardrails. The function rejects trades that breach either cap and rejects probabilities outside [0, 1].

## Sizing

Quarter-Kelly tier per the growth-aggressive ladder (CLAUDE.md). The sleeve never proposes more than quarter-Kelly itself; promotion to half- or three-quarter-Kelly requires the live-trade gates downstream. Per-name 300 USD hard cap is enforced at EV construction time.

## Paper promotion gate

**BLOCKED.** Synthetic kernel cannot satisfy the locked thresholds and cannot produce a real verdict. Re-evaluation post-Wave-G under the Lumibot + ThetaData kernel.

## Locked constants — for the post-Wave-G re-sweep

The following constants are frozen in code and must not be modified before the real-kernel re-run:

```
SLEEVE_QB_HIT_RATE_FLOOR        = 0.45
SLEEVE_QB_PROFIT_FACTOR_FLOOR   = 1.40
SLEEVE_QB_SHARPE_FLOOR          = 1.00
SLEEVE_QB_MAX_DD_CEILING        = 0.15
SLEEVE_QB_MIN_TRADES            = 150
SLEEVE_QB_T_STAT_FLOOR          = 2.00
SLEEVE_QB_OOS_IS_RATIO_FLOOR    = 0.70
QUARTER_KELLY_NOTIONAL_CAP      = 0.020
PER_NAME_HARD_CAP_USD           = 300.0
DEFAULT_BID_ASK_HALF_SPREAD_BPS = 35.0
DEFAULT_COMMISSION_PER_CONTRACT_USD = 0.65
TARGET_GRID_SIZE                = 230
DEFAULT_UNIVERSE_SIZE           = 30
WALK_FORWARD_FOLDS              = 5 (2021-01 → 2025-10)

QUALITY_FCF_MARGIN_FLOORS           = {strict: 0.18, moderate: 0.12, lenient: 0.06}
QUALITY_NET_DEBT_TO_EBITDA_CEILINGS = {strict: 1.0,  moderate: 2.0,  lenient: 3.5}
QUALITY_ROIC_FLOORS                 = {strict: 0.18, moderate: 0.12, lenient: 0.08}
QUALITY_EPS_STABILITY_CEILINGS      = {strict: 0.20, moderate: 0.35, lenient: 0.60}
```

Param-grid axes (consolidation lookbacks, breakout thresholds, volume filters, IV-rank bands, option structures, DTEs, profit targets, stops, time stops, quality tiers) are also frozen at the values shown in `sleeve_qb.py`.

## Files added

- `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py`
- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_qb.py` (sleeve module — strict typing, ruff + mypy clean)
- `libs/optionsr_compute/scripts/run_sleeve_qb_research.py` (walk-forward driver)
- `libs/optionsr_compute/tests/test_sleeve_qb.py` (45 tests, 100 % line + branch coverage)

## Methodology summary

1. **Universe construction.** 30 large-cap optionable equities passing the moderate quality tier and demonstrating ATR-relative breakout history. Pluggable via `QualityScreenRow` so the live ThetaData + fundamentals feed swaps in once cache is seeded.
2. **Param grid.** 10-axis Cartesian product (B4 axes plus `quality_tier`), viability-filtered per the §2.7 breakout-continuation priors and tier-aware pruning, strided to 230 rows.
3. **Walk-forward folds.** 5 rolling test windows from 2021-01-01 through 2025-10-01.
4. **Sweep.** 30 × 230 × 5 = 34,500 jobs through `run_local_sweep` (synthetic kernel) inside the 50K Modal job cap and the 40 USD budget ceiling.
5. **Eight-gate filter.** Locked QB thresholds in `sleeve_qb_thresholds()`; aggregate per-row evaluation in `check_promotion`.
6. **EV calculation.** `compute_breakout_ev` enforces quarter-Kelly + per-name hard cap and subtracts spread + commission.
7. **Quarter-Kelly sizing.** Encoded as the locked `QUARTER_KELLY_NOTIONAL_CAP = 0.020`.
8. **Paper promotion gate.** Fail-closed on the synthetic kernel — promotion blocked, sleeve gated.
9. **Research report.** This file.
10. **PR.** `feat/sleeve-qb-research` against `main` (off `feat/modal-compute-infra`).

## Six-bullet summary

- Grid size: 230 viable param rows (post §2.7 viability filter, 10-axis Cartesian)
- Universe: 30 quality-filtered large-cap names
- Total jobs: 34,500 (under 50K cap)
- Sweep result rows: 34,500 (kernel_version=`0.0.1-synthetic`)
- Promotion decision: passed=False, n_passed=0/230 — fail-closed and correct
- Top failing gates: `param_robustness` (230 / 230), `max_drawdown` (229 / 230)

## Caveats

The `_backtest_kernel` in `libs/optionsr_compute/src/optionsr_compute/modal_runner.py` is a deterministic synthetic placeholder (`kernel_version=0.0.1-synthetic`) introduced in Wave B to verify the substrate. It produces hash-seeded random P&L with no relationship to either the breakout signal or the quality filter. Until the real Lumibot + ThetaData kernel lands in Wave G, no parameter row — locked or perturbed — can produce a true QB verdict. The numbers above describe the substrate's behaviour under the locked thresholds, not the Quality Breakout edge itself.

## Next steps

1. Wave G wires the Lumibot + ThetaData kernel into `_backtest_kernel`.
2. Re-run `python libs/optionsr_compute/scripts/run_sleeve_qb_research.py --use-modal --upload-s3` against the real kernel without modifying the locked constants.
3. Add per-row perturbation series to the driver so gate 6 (param robustness) evaluates against the locked k-of-n contract.
4. Compare QB real-kernel sweep results against B4 real-kernel sweep results on the same fold layout: the QB hypothesis is that the quality filter compresses tail-loss incidence and lifts OOS / IS robustness even as it shrinks raw sample size.
5. On a real-kernel pass, lift the paper promotion gate, allocate at quarter-Kelly with the per-name hard cap, monitor four weeks of paper Sharpe, and route to the live ladder if Sharpe ≥ 0.8.
