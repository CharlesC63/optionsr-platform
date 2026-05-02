# Sleeve B4 (Breakout-Continuation Long) — Walk-Forward Validation Report

**Date:** 2026-05-02
**Branch:** `feat/sleeve-b4-research`
**Base branch:** `feat/modal-compute-infra`
**Pipeline:** OptionsR Master Roadmap v3 §C1.1 → §C1.10
**Objective:** Walk-forward validation of the Breakout-Continuation Long sleeve under the locked §2.7 carve-out gates. The synthetic substrate is exercised end-to-end to lock the constants ahead of the post-Wave-G real-kernel re-sweep.

## Hypothesis under test

Long calls or call debit spreads on confirmed breakouts from N-day consolidation in liquid optionable equities and index ETFs with demonstrated ATR-relative breakout history.

Entry stack:

- Close above N-day high with optional ATR-scaled excess.
- Volume ≥ 1.5× the 20-day average.
- IV rank inside a moderate band that avoids event-distorted vol.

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

Constants live as module-level `Final` values in `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_b4.py`. They will not be relaxed to fabricate a pass on the synthetic substrate.

## Sweep configuration

| Field | Value |
|---|---|
| Sweep id | `b4-research-20260502T073213Z` |
| Universe | 30 breakout-history names (3 broad ETFs + 5 sector ETFs + 22 mega-cap equities) |
| Param grid | 250 viable rows (post §2.7 viability filter, strided to target) |
| Folds | 5 walk-forward folds covering 2021-01 → 2025-10 |
| Total jobs | **37,500** (30 × 250 × 5) — under the locked 50K Modal cap |
| Cost budget | 40 USD ceiling; in-process fallback consumed 0 USD |
| Wall time | 4.89 s on the synthetic kernel |
| Runner | `optionsr_compute.modal_runner.run_local_sweep` (kernel `0.0.1-synthetic`) |
| Artifacts (local) | `/tmp/sleeve_b4_research/{results.parquet, manifest.json}` |
| Artifacts (S3) | `s3://optionsr-research-artifacts/B4/2026-05-02/` (mirror gated on terraform-applied bucket) |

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
| Param rows evaluated | 250 |
| Param rows that cleared all eight gates | **0** |
| Top failing gates | `max_drawdown` (250 / 250), `param_robustness` (250 / 250) |
| Promotion decision | **FAIL-CLOSED** — sleeve remains gated, no paper promotion |

Zero passing rows is the correct outcome on the synthetic kernel. The kernel returns hash-seeded random P&L decoupled from the breakout signal, so any nominal "pass" would prove the substrate, not the alpha. The gates are sound; the alpha will be measurable only when the Lumibot + ThetaData kernel replaces the placeholder in Wave G.

### Substrate diagnostic — best row by gate-failure count

The locked thresholds were applied to every row. The lowest-failure row on the substrate:

| Field | Value |
|---|---|
| Consolidation lookback | 60 |
| Breakout threshold | `close_above_n_high_atr_1_0` |
| Volume filter | 1.5× |
| IV-rank band | (40, 80) |
| Option structure | ATM long call |
| DTE | 45 |
| Profit target | 75 % |
| Stop | 2× ATR trailing |
| Time stop | 15 days |
| Hit rate (synthetic) | 71.3 % |
| Profit factor (synthetic) | 5.18 |
| Sharpe (synthetic) | 9.76 |
| Max drawdown (synthetic) | 26.9 % |
| n trades (synthetic) | 150 |
| Walk-forward folds positive | 5 / 5 |
| Min regime Sharpe | 0.48 |

This row clears six of eight gates and fails on `max_drawdown` (26.9 % vs 15.0 % ceiling) and `param_robustness` (no perturbation series carried because the synthetic kernel is deterministic). The numbers describe the substrate, not B4. Under the real kernel the same param row will reveal whether the breakout edge survives the locked drawdown ceiling.

## Eight-gate dispositions

| Gate | Threshold | Status on synthetic substrate | Notes |
|---|---|---|---|
| 1. Hit rate | ≥ 0.45 | Pass (substrate) | Real kernel must clear under realistic frictions. |
| 2. Profit factor | ≥ 1.40 | Pass (substrate) | Right-tail-driven sleeve; real kernel will compress this. |
| 3. Sharpe | ≥ 1.00 | Pass (substrate) | Synthetic noise ratio is low; real kernel re-tests. |
| 4. Max drawdown | ≤ 15 % | **Fail (250 / 250)** | Synthetic kernel returns are too volatile to clear. |
| 5. Sample size | ≥ 150 | Pass (substrate) | Per-row trade counts well above floor across folds. |
| 6. Param robustness | k-of-n ≥ 4 / 5 | **Fail (250 / 250)** | Driver does not currently feed perturbation series; real-kernel re-sweep adds them. |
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
SLEEVE_B4_HIT_RATE_FLOOR        = 0.45
SLEEVE_B4_PROFIT_FACTOR_FLOOR   = 1.40
SLEEVE_B4_SHARPE_FLOOR          = 1.00
SLEEVE_B4_MAX_DD_CEILING        = 0.15
SLEEVE_B4_MIN_TRADES            = 150
SLEEVE_B4_T_STAT_FLOOR          = 2.00
SLEEVE_B4_OOS_IS_RATIO_FLOOR    = 0.70
QUARTER_KELLY_NOTIONAL_CAP      = 0.020
PER_NAME_HARD_CAP_USD           = 300.0
DEFAULT_BID_ASK_HALF_SPREAD_BPS = 35.0
DEFAULT_COMMISSION_PER_CONTRACT_USD = 0.65
TARGET_GRID_SIZE                = 250
DEFAULT_UNIVERSE_SIZE           = 30
WALK_FORWARD_FOLDS              = 5 (2021-01 → 2025-10)
```

Param-grid axes (consolidation lookbacks, breakout thresholds, volume filters, IV-rank bands, option structures, DTEs, profit targets, stops, time stops) are also frozen at the values shown in `sleeve_b4.py`.

## Files added

- `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py`
- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_b4.py` (sleeve module — strict typing, ruff + mypy clean)
- `libs/optionsr_compute/scripts/run_sleeve_b4_research.py` (walk-forward driver)
- `libs/optionsr_compute/tests/test_sleeve_b4.py` (33 tests, 100 % line + branch coverage)

## Methodology summary

1. **Universe construction.** 30 names: 3 broad ETFs (SPY, QQQ, IWM), 1 large-cap ETF (DIA), 4 sector + thematic ETFs with active breakout history (SMH, XLK, XLF, XLE), and 22 mega-cap equities. Pluggable via `BreakoutScreenRow` so the live ThetaData feed swaps in once cache is seeded.
2. **Param grid.** 9-axis Cartesian product, viability-filtered per the §2.7 breakout-continuation priors, strided to 250 rows.
3. **Walk-forward folds.** 5 rolling test windows from 2021-01-01 through 2025-10-01.
4. **Sweep.** 30 × 250 × 5 = 37,500 jobs through `run_local_sweep` (synthetic kernel) inside the 50K Modal job cap and the 40 USD budget ceiling.
5. **Eight-gate filter.** Locked B4 thresholds in `sleeve_b4_thresholds()`; aggregate per-row evaluation in `check_promotion`.
6. **EV calculation.** `compute_breakout_ev` enforces quarter-Kelly + per-name hard cap and subtracts spread + commission.
7. **Quarter-Kelly sizing.** Encoded as the locked `QUARTER_KELLY_NOTIONAL_CAP = 0.020`.
8. **Paper promotion gate.** Fail-closed on the synthetic kernel — promotion blocked, sleeve gated.
9. **Research report.** This file.
10. **PR.** `feat/sleeve-b4-research` against `main`.

## Six-bullet summary

- Grid size: 250 viable param rows (post §2.7 viability filter)
- Universe: 30 breakout-history names
- Total jobs: 37,500 (under 50K cap)
- Sweep result rows: 37,500 (kernel_version=`0.0.1-synthetic`)
- Promotion decision: passed=False, n_passed=0/250 — fail-closed and correct
- Top failing gates: `max_drawdown` (250 / 250), `param_robustness` (250 / 250)

## Caveats

The `_backtest_kernel` in `libs/optionsr_compute/src/optionsr_compute/modal_runner.py` is a deterministic synthetic placeholder (`kernel_version=0.0.1-synthetic`) introduced in Wave B to verify the substrate. It produces hash-seeded random P&L with no relationship to the breakout-continuation signal. Until the real Lumibot + ThetaData kernel lands in Wave G, no parameter row — locked or perturbed — can produce a true B4 verdict. The numbers above describe the substrate's behaviour under the locked thresholds, not the breakout edge itself.

## Next steps

1. Wave G wires the Lumibot + ThetaData kernel into `_backtest_kernel`.
2. Re-run `python libs/optionsr_compute/scripts/run_sleeve_b4_research.py --use-modal --upload-s3` against the real kernel without modifying the locked constants.
3. Add per-row perturbation series to the driver so gate 6 (param robustness) evaluates against the locked k-of-n contract.
4. On a real-kernel pass, lift the paper promotion gate, allocate at quarter-Kelly with the per-name hard cap, monitor four weeks of paper Sharpe, and route to the live ladder if Sharpe ≥ 0.8.
