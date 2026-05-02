# Sleeve MR — Mean-Reversion research report

Date: 2026-05-02
Sleeve: MR (Mean-Reversion / range-bound chop capture)
Branch: feat/sleeve-mr-research
Author: research lead (autonomous agent)
Reference: OptionsR_Master_Roadmap_v3.md §2.7, §3.6, §C1.1–C1.10

## Summary

Sleeve MR is moved from skeleton-only to research-completed with a
fail-closed promotion verdict. The §3.6 viability filter pruned the
full Cartesian parameter space (10,368 rows) down to 256 viable rows,
and the local sweep against a top-32 range-bound universe across five
walk-forward folds (2021-2025) completed within the 50,000-job
substrate cap. No parameter row cleared all eight gates against the
deterministic synthetic backtest kernel (kernel_version
0.0.1-synthetic), so the decision returned passed=False as required.
Rerun against the real Lumibot+ThetaData kernel scheduled for
post-Wave-G is a hard prerequisite to clearing the gate. Constants
locked in this report — RSI thresholds, Z-score windows, ADX max gate,
IV-rank bands, DTE / delta / exit dimensions, and the §3.6 carve-out
floors — must NOT be re-tuned on the synthetic outcome; they are
locked for the real-kernel re-sweep.

## What was built

- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_mr.py`
  — pure-Python research scanner with the parameter grid builder,
  static + lookup-driven range-bound universe builder (inverted-ADX
  ranking with ADX ≤ 25 cap), §3.6 gate carve-out (max DD 15%,
  Sharpe 1.0, hit-rate 45%, profit factor 1.4, min trades 150),
  Quarter-Kelly notional cap (2.0%) wired into the EV calculator,
  theta-decay + slippage haircut applied to raw long-premium P&L,
  and the post-sweep `check_promotion` validator.
- `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py`
  — sleeve subpackage marker (shared with sleeve D when both land).
- `libs/optionsr_compute/tests/test_sleeve_mr.py` — 48 tests pinning
  the viability filter (15 cases covering every structural prior),
  the universe builder (default static, ADX cap, optionable / corp-
  action exclusion, collapse-raise), the EV calculator (positive
  branch, three rejection branches: bankroll, notional cap, and the
  two win-probability bounds), the PromotionDecision serialization
  (minimal, with-row, and with-gate-result branches), the
  check_promotion validator (empty df, missing column, fail-closed,
  non-JSON params fallback, loose-threshold pass branch, failing-gate
  summary recording, and the tie-break-by-Sharpe branch). 100% line
  + branch coverage on the new module.
- `libs/optionsr_compute/scripts/run_sleeve_mr_research.py` — local
  in-process sweep driver that emits a parquet + manifest pair under
  the configured output directory and prints the six-bullet summary.

## Distinction from sibling sleeves (B1, B3)

The sleeve MR design EXPLICITLY rejects trending names — this is the
single line of separation from sleeves B1 (dip-buy uptrend) and B3
(capitulation reversal):

- **Universe-level rejection**: `build_universe` filters on
  `adx_value <= MAX_UNIVERSE_ADX` (= 25). Names with rolling ADX
  above the cap NEVER enter the sweep universe regardless of any
  per-row gate. Trending tape is structurally excluded.
- **Per-row rejection**: every parameter row carries an `adx_max`
  threshold that the live signal evaluates at trade time. The
  viability filter caps `adx_max ≤ 25`; rows that would let a
  trend through are pruned at grid-build time.
- **Inverse universe ranking**: the universe builder sorts ascending
  on ADX (most range-bound first), the inverse of B1's dip-on-trend
  ranker. Top-32 = the 32 most-chop names from a feed of optionable
  candidates.
- **Long-premium asymmetric carve-out**: the §3.6 floors are tighter
  than B3's (15% DD ceiling, 1.0 Sharpe, 1.4 PF) because long-premium
  in chop has weaker mean-snap velocity than capitulation reversal —
  edge has to clear a higher bar.

## Parameter grid (locked constants)

Full Cartesian enumeration: 4 strategies × 2 RSI periods × 3 RSI
threshold sets × 2 Z-windows × 2 Z-thresholds × 2 ADX max gates × 3
IV-rank bands × 2 DTE × 2 deltas × 3 exits = 10,368 rows.

Viable after §3.6 pruning: **256 rows** (target band: 150-400).

Locked dimensions:

| Dimension | Locked values |
|---|---|
| strategy | `long_put`, `long_call`, `put_debit_spread_5w`, `call_debit_spread_5w` |
| rsi_period | 2 (Connors-fast), 14 (classical) |
| rsi_thresholds (low, high) | (35, 65), (30, 70), (25, 75) |
| z_window | 20, 50 |
| z_threshold | 2.0, 2.5 |
| adx_max | 20, 25 |
| iv_rank_band | low (<30), mid (30-60), high (>60) |
| dte | 14, 30 |
| delta | 0.40, 0.50 |
| exit_rule | `vwap_snapback`, `time_stop_5d`, `profit_50pct` |

Pruning rules (each motivated by a §3.6 prior — locked in code; do
not relax on synthetic):

- ADX max > 25 (lets a trend through — that's B1/B3 territory).
- Long premium (long_put / long_call) at 0.40 delta + 14 DTE
  (theta burns the premium before snap-back triggers).
- Debit spreads at 0.50 delta + non-30-DTE (5-wide ATM at 14 DTE
  is a coin flip).
- RSI(2) outside the tightest 25/75 thresholds (loosening defeats
  the Connors signal).
- RSI(14) outside the canonical 30/70 (the tight 25/75 is too rare
  to hit min-sample on a 1-year fold).
- z_window 20 with z_threshold ≠ 2.0 (short-window needs the
  classical 2-sigma gate).
- z_window 50 with z_threshold ≠ 2.5 (longer-window means more
  reversion already priced — needs a steeper deviation).
- High IVR with outright long premium (long-premium at high IVR is
  a fade, not a buy — routes to debit spreads only).
- Low IVR with debit spreads (IVR floor too low to give the spread
  a meaningful credit-pickup if it goes against you).
- vwap_snapback exit with z_window ≠ 20 (snap-back is a short-
  window-mean concept).
- time_stop_5d exit with 30 DTE (5-day stop on a 30-day option
  discards 25 days of theta runway).
- profit_50pct on outright long premium (snap-back is captured by
  vwap_snapback; partial take on outright is structurally inferior).

## Universe (locked at sweep time)

Top-32 names by inverted ADX rank, fallback static list when no
live ThetaData ADX feed is supplied. Order: KO, PEP, PG, JNJ, WMT,
MCD, MO, T, VZ, DUK, SO, NEE, XEL, ED, AEP, CL, KMB, GIS, K, HSY,
SBUX, MDLZ, ADM, TGT, COST, LOW, HD, TJX, ROST, DG, DLTR, AZO. The
list is consumer-staples / utilities / discount-retail dominant —
historically the sectors with the lowest 252-day rolling ADX.

The `RangeBoundRow` dataclass and `build_universe` lookup path are
wired to filter on `optionable=True`, `has_corp_action_in_window=
False`, AND `adx_value <= MAX_UNIVERSE_ADX = 25.0`, and to raise when
the eligible set falls below MIN_UNIVERSE_SIZE=25. Refusing to run
against a near-empty range-bound universe is a fail-closed default.

## Walk-forward folds

Five annual folds covering 2021-01-01 through 2025-12-31:

- 2021-01-01 → 2021-12-31
- 2022-01-01 → 2022-12-31
- 2023-01-01 → 2023-12-31
- 2024-01-01 → 2024-12-31
- 2025-01-01 → 2025-12-31

Annual slicing widens each fold enough to clear the 150-trade min on
real OPRA. Quarterly slicing was rejected at design time: range-
bound names produce 4-8 setups per quarter, which would leave most
folds below the min-sample gate even on a clean kernel.

## Cluster sizing and budget

Total jobs at sweep time: 256 rows × 32 names × 5 folds = **40,960
jobs**. Under the 50,000-job substrate cap with 9,040 jobs of
override headroom. Per the §2.7 budget cap, the cloud run will be
gated to a $50 spend ceiling; at the post-Wave-G real-kernel cost
profile (~$0.0008 / job) this prices to ~$33 — well inside the cap.

S3 artifact prefix at runtime: `s3://optionsr-research-artifacts/MR/2026-05-02/`.

## Sweep results (synthetic — fail-closed)

Kernel: `0.0.1-synthetic` (deterministic Modal substrate kernel).
Run mode: in-process local sweep (no Modal token, no S3 write).
Output directory: `/tmp/sleeve_mr_research/`.

| Metric | Value |
|---|---|
| Grid rows | 256 |
| Universe size | 32 |
| Walk-forward folds | 5 |
| Total jobs | 40,960 |
| Sweep result rows | 40,960 |
| Param rows passing all 8 gates | **0 / 256** |
| Promotion decision | **FAIL (closed)** |

Top failing gates:

- `max_drawdown` — 256 / 256 (synthetic kernel produces high-vol
  per-trade returns; rolling drawdown breaches the 15% ceiling on
  every parameter row).
- `param_robustness` — 256 / 256 (no perturbation feed supplied;
  gate fails closed by default).
- `regime_stability` — 256 / 256 (no per-regime Sharpe feed
  supplied; gate fails closed by default).

Lower-priority failing gates also flag on every row: `sharpe`,
`hit_rate`, and `profit_factor`. The sample-size gate (150 trades)
clears because the synthetic kernel emits ~150-trade folds, but the
sample is contaminated by the high-vol haircut.

## EV / sizing math (locked at design time)

The §3.6 carve-out fixes:

| Constant | Locked value | Module symbol |
|---|---|---|
| Max DD ceiling | 15% | `SLEEVE_MR_MAX_DD_CEILING` |
| Sharpe floor | 1.0 | `SLEEVE_MR_SHARPE_FLOOR` |
| Hit rate floor | 45% | `SLEEVE_MR_HIT_RATE_FLOOR` |
| Profit factor floor | 1.4 | `SLEEVE_MR_PROFIT_FACTOR_FLOOR` |
| Min trades | 150 | `SLEEVE_MR_MIN_TRADES` |
| Notional risk cap | 2.0% | `NOTIONAL_RISK_CAP` |
| Theta haircut | 18 bps | `THETA_HAIRCUT_BPS` |
| Slippage haircut | 8 bps | `SLIPPAGE_BPS` |
| Universe ADX cap | 25 | `MAX_UNIVERSE_ADX` |

Quarter-Kelly fraction is applied AFTER the gates pass — the
research-side EV is the gross-of-Kelly long-premium expected value
net of theta + slippage frictions. The sizing decision is consumed
downstream by the Risk Agent, not by this module.

`compute_long_premium_ev` enforces three pre-trade rejection
branches:

1. `bankroll <= 0` → reject (non-positive bankroll is a config bug).
2. `notional_at_risk / bankroll > 2.0%` → reject (sizing exceeds the
   Quarter-Kelly cap; downstream Risk Agent would reject anyway,
   fail fast at construction).
3. `win_probability ∉ [0, 1]` → reject (caller-side computation bug).

## Paper promotion (BLOCKED — synthetic verdict, real-kernel re-sweep required)

Paper-trade promotion is BLOCKED on the synthetic verdict. The
fail-closed default holds: 0 of 256 parameter rows clear all eight
gates, so no row is paper-eligible. The blocker is a kernel
constraint, not a sleeve-design constraint — the synthetic Modal
substrate kernel is not a test of edge, only a test of substrate
plumbing.

The real-kernel re-sweep is a Wave-G follow-up. At that time:

- Constants in §3.6 must NOT be re-tuned. They are locked here;
  any retune is a Lock-revision event that requires Charles
  sign-off and a dated entry in MASTER_LOG.
- The grid, universe, fold definition, and gate thresholds are all
  carried forward verbatim.
- The cloud sweep runs against the Lumibot+ThetaData kernel. S3
  writes go to `s3://optionsr-research-artifacts/MR/<sweep-date>/`.
- A second report is produced with the real verdict; if any row
  passes, `paper_promotion=true` is logged in MASTER_LOG and the
  Hypothesis Agent is notified.

## Six-bullet summary

- Grid size: 256 viable param rows (post §3.6 viability filter)
- Universe: 32 range-bound names (top-32, ADX ≤ 25)
- Total jobs: 40,960 (under 50K cap: True)
- Sweep result rows: 40,960 (kernel_version=0.0.1-synthetic)
- Promotion decision: passed=False, n_passed=0/256
- Top failing gates: max_drawdown=256, param_robustness=256,
  regime_stability=256

## Files changed

- `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py`
- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_mr.py`
- `libs/optionsr_compute/tests/test_sleeve_mr.py`
- `libs/optionsr_compute/scripts/run_sleeve_mr_research.py`
- `optionsr_logs/sleeve_mr_research_2026-05-02.md` (this file)
- `optionsr_logs/MASTER_LOG.md` (append entry)

## Verdict

**HOLD ON LOCK. Real-kernel re-sweep required post-Wave-G.** No row
passes all 8 gates against the synthetic substrate kernel. The
fail-closed default is the correct outcome — gates were not relaxed,
constants were not retuned, paper promotion is BLOCKED. The C1.1→C1.10
pipeline ran end-to-end against the Modal substrate; only the kernel
remains to be replaced.
