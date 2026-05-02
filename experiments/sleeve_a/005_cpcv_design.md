# Sleeve A — Combinatorial Purged Cross-Validation (CPCV) Design

**Phase:** 1 (Research, planning only)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `experiments/sleeve_a/001_hypothesis.md` — DC-4 (CPCV ≥ 80% paths positive) is a hard pass criterion
- `experiments/sleeve_a/004_walk_forward_design.md` — companion validation; CPCV is the deeper probe
- `OptionsR_Rebuild_Master_Plan_v2.md` §10 (Gate 1)
- López de Prado, *Advances in Financial Machine Learning*, Ch. 12 — CPCV reference

---

## 1. Why CPCV

Walk-forward (`004_walk_forward_design.md`) tests parameter stability across rolling windows. CPCV tests **path stability**: it generates many overlapping (train, test) splits and reports the distribution of OOS Sharpe across them. A strategy that clears 4-of-4 walk-forward folds but fails CPCV means the four chosen folds were lucky; the broader path distribution shows the truth.

Gate 1 (`OptionsR_Rebuild_Master_Plan_v2.md` §10) requires:
- ≥ 80% of combinatorial paths show positive OOS Sharpe.

This is the headline number Sleeve A must produce.

## 2. CPCV configuration

Per the standard López de Prado layout:

| Parameter | Value | Rationale |
|---|---|---|
| Number of groups (N) | **10** | Splits the 2020–2025 window into 10 contiguous segments of ~150 trading days each. |
| Test groups per split (k) | **2** | Two groups held out as test, eight as train — matches `OptionsR_Rebuild_Master_Plan_v2.md` §10 spec for 45 paths. |
| Number of unique splits | **C(10, 2) = 45** | Each split is one (train, test) pair where 2 of 10 groups are test. |
| Number of distinct paths | **45** | Each unique combination of test groups defines one OOS path. |
| Purge gap | **5 bars** | Longer than the longest within-trade label-leakage horizon (entry-to-fill is intraday; trade exits within 60 days but the label is dollar PnL at exit, computed only after exit, so the "label" is fully revealed at trade close, not at entry — 5 bars covers any residual signal/label overlap from indicator lookbacks). |
| Embargo | **15 bars** (~1% of 1,512 total bars) | Applied on each side of every test group. Prevents leakage where a trade entered just before the test boundary but exited inside the test window contaminates training PnL. |

### 2.1 Group construction

Groups are **contiguous time blocks**, not random samples. Random-shuffle CPCV destroys the time ordering and is invalid for time-series with autocorrelated returns. Each of the 10 groups is approximately 150 trading days (~7 calendar months):

```
Group 1: 2020-01-01..2020-08-15  (~152 days)
Group 2: 2020-08-16..2021-04-01  (~152 days)
Group 3: 2021-04-02..2021-11-15  (~152 days)
...
Group 10: 2025-05-15..2025-12-31  (~152 days)
```

Boundary days are adjusted to land on a session boundary so that no bar straddles two groups.

### 2.2 Purge and embargo mechanics

For each split with test groups {g_a, g_b}:
- The training set is groups {1..10} \ {g_a, g_b}.
- The 5 trading days **before** the start of g_a (and g_b) and the 5 trading days **after** the end of g_a (and g_b) are removed from training (purged) — these are the bars whose features could be contaminated by the test labels.
- Additionally, 15 trading days on each side are embargoed — features are computed but the training **label** for trades entered in the embargo zone is masked. This is the standard López de Prado "embargo" applied symmetrically, not only on the post-test side.

The 5-bar purge is conservative for Sleeve A because the longest indicator lookback is 252 bars, but the **label** (trade PnL) is only finalized at trade exit. Trades exiting near a group boundary cannot leak into the next group's features because the features only depend on bars ≤ entry, not on the trade's exit. The purge is therefore mostly a safety belt, not a strictly necessary widening — but Gate 1 demands the discipline anyway.

## 3. What is computed per path

For each of the 45 paths, the engine:

1. Fits Optuna parameters on the training set of that path (200 trials, same search space as `004_walk_forward_design.md`).
2. Locks θ.
3. Runs the backtest on the two test groups using θ.
4. Records OOS Sharpe, hit rate, max DD, number of trades, post-haircut EV mean and 95% CI.

This means **9,000 backtest invocations** for the full CPCV run (45 paths × 200 trials). At 15 minutes per invocation single-threaded, that is 2,250 hours = 94 days. Parallelization is mandatory; see §6.

## 4. Output metrics (Gate 1 evaluation)

Per `OptionsR_Rebuild_Master_Plan_v2.md` §10 enforcement (`WalkForwardResults.cpcv_paths`):

| Metric | Threshold | Description |
|---|---|---|
| `cpcv_pct_paths_positive` | ≥ 80% | Fraction of 45 paths with OOS Sharpe > 0 |
| `cpcv_mean_sharpe` | reported | Mean OOS Sharpe across paths |
| `cpcv_std_sharpe` | reported | Std OOS Sharpe across paths — measure of path stability |
| `cpcv_p25_sharpe` | reported | 25th percentile OOS Sharpe |
| `cpcv_p05_sharpe` | reported | 5th percentile OOS Sharpe — tail risk |
| `cpcv_hit_rate_mean` | reported | Mean hit rate across paths |
| `cpcv_hit_rate_p25` | reported | 25th percentile hit rate |
| `cpcv_max_dd_p95` | reported | 95th-percentile max drawdown across paths — worst-case |

### 4.1 Pass thresholds (full)

In addition to Gate 1's headline (`pct_paths_positive ≥ 80%`):

- `cpcv_mean_sharpe > 0.4` after stress fill.
- `cpcv_p25_sharpe > 0` (75% of paths above zero is stronger than 80% positive).
- `cpcv_max_dd_p95 < 30%` (worst-case fold drawdown is bounded).

### 4.2 Failure-mode interpretation

| Symptom | Interpretation |
|---|---|
| `pct_positive ≥ 80%` but `mean_sharpe < 0.4` | Edge is real but thin; sleeve goes live at eighth-Kelly only and stays there longer |
| `pct_positive < 80%` and `mean_sharpe > 0` | Asymmetry: a few paths drag the mean up; sleeve is not robust |
| `pct_positive ≥ 80%` and `std_sharpe / mean_sharpe > 1.0` | High path-to-path variance; expect operational drawdowns wider than backtest implies |
| `cpcv_max_dd_p95 > 30%` | Tail risk too large for $6K bankroll — even with eighth-Kelly the worst path could draw down > $1,800 |

## 5. Win-rate distribution per path

Beyond Sharpe, the per-path hit rate distribution is reported. Sleeve A's legacy hit rate is 57.9% (`OptionsUltra` §17.2). Acceptance criteria:

- `cpcv_hit_rate_mean > 0.50` (must beat coin flip after friction).
- `cpcv_hit_rate_p25 > 0.45` (75% of paths have hit rate ≥ 0.45 — bounded downside).

A path with hit rate < 0.45 but positive Sharpe is fine in principle (asymmetric payoffs allow it), but multiple such paths is a flag that the strategy is high-variance and the eighth-Kelly sizing assumption is critical.

## 6. Compute budget

CPCV is the most expensive part of validation. Budget:

- 45 paths × 200 Optuna trials × 1 backtest each = 9,000 backtest invocations.
- At 15 min single-threaded → 2,250 hours.
- At 32-way parallelism → 70 hours (~3 days).
- At 64-way (cloud burst) → 35 hours.

**Recommendation:** Phase 2 runs CPCV on a 64-core EC2 spot fleet, ~$50 of compute. The CPCV run is gated; it only runs after walk-forward (Gate 4) clears, so we do not waste compute on a sleeve that already failed.

The Optuna trial count per path can be reduced to 100 (vs walk-forward's 200) without much loss because each path's training set is larger (8 of 10 groups ≈ 1,200 bars). Pruning at 50 trades per trial is preserved.

## 7. CPCV vs walk-forward — what each tells you

| Question | Best test | Sleeve A target |
|---|---|---|
| Does the strategy work in the next quarter, given the prior year of data? | Walk-forward | Gate 4: 4/4 feature folds positive |
| Does the strategy work, full stop, on this universe and date range? | CPCV | Gate 1: ≥ 80% of 45 paths positive |
| Are the parameters stable? | Walk-forward θ-distance | Modal θ used live |
| Is the result overfit? | DSR + PBO | Gate 2 + 3 |
| Is the result lucky? | Random baseline + CPCV tail | Δ Sharpe ≥ 0.4; cpcv_p05_sharpe |

CPCV's strength is the size of its test sample — 45 OOS evaluations vs walk-forward's 20 — and its symmetric coverage of every part of history. Walk-forward's strength is its closeness to the operational pattern (fit on past, deploy on future).

Both must pass.

## 8. Implementation notes (Phase 2)

The Phase 2 CPCV implementation lives in `libs/optionsr_validate/cpcv.py`:

```python
def cpcv_run(
    feature_panel: pd.DataFrame,
    label_fn: Callable[[pd.DataFrame], pd.DataFrame],
    backtest_fn: Callable[[Params, IndexSlice], TradeRows],
    optuna_search_space: SearchSpace,
    n_groups: int = 10,
    k_test: int = 2,
    purge_bars: int = 5,
    embargo_bars: int = 15,
    n_trials: int = 100,
    seed: int = 0xC0FFEE,
) -> CpcvResults: ...
```

The `CpcvResults` dataclass contains the per-path metric panel + the aggregate Gate 1 numbers. CI test on a 1-year toy fixture asserts the engine produces 45 paths and the metric distribution shape matches expectations.

## 9. Reproducibility and CI

CPCV runs are large but deterministic. Reproducibility requirements:

- **Random seed.** Default `0xC0FFEE` for the Optuna sampler inside each path. The 45 paths themselves are deterministic from the group construction.
- **Run metadata.** Each CPCV run writes a `run_metadata.json` with `git_sha`, `data_hash`, `optuna_version`, `python_version`, `engine_version`, `seed`, and the 45 path definitions (which group indexes are test).
- **Idempotency.** Re-running with same metadata reproduces identical per-path metrics within float tolerance. CI test on a 1-year toy fixture asserts byte-identical `cpcv_paths.parquet` row hashes.
- **Partial-run recovery.** If a CPCV run crashes mid-way, the engine writes a checkpoint per completed path; on restart it picks up from the next path. This matters for the 70-hour wall-clock runs where a transient AWS spot interruption is plausible.

## 10. CPCV vs the random-baseline test

The random-baseline test (`001_hypothesis.md` Prediction 4 and `004_walk_forward_design.md` §7.4) and CPCV are **complementary**, not redundant:

- The random baseline asks: "is the signal better than randomly picking entry days?"
- CPCV asks: "is the signal robust across many overlapping (train, test) splits?"

A strategy can clear the random baseline (the gating logic adds value over random entry) yet fail CPCV (the gating logic is sensitive to which years are test). Both are needed.

For Sleeve A, we report:
- `random_baseline_sharpe_mean` per CPCV path's test groups, alongside `oos_sharpe`. The Δ Sharpe per path is the per-path edge over random.
- The 45-path average Δ Sharpe — the strategy's robust edge over random across the full date range. Target ≥ +0.4.

## 11. Open questions Charles must close

1. **N=10 vs N=8 vs N=12 groups.** N=10 yields 45 paths — clean number. N=8 yields 28 paths (cheaper but less coverage). N=12 yields 66 paths (richer but expensive). Default 10. Confirm.
2. **k=2 vs k=3 test groups.** k=2 yields 45 paths; k=3 yields 120 paths (too many — the multiplicity correction in DSR becomes punishing). Default 2.
3. **Purge gap.** 5 bars default. Sleeve A entries depend on a 252-bar lookback and a 60-day held trade. The label (PnL) is set at trade close. Default purge of 5 bars is a "feature-side" purge; the 60-day in-flight trade is naturally embargoed because the engine refuses to enter trades whose hold would overlap the test window. Confirm.
4. **Embargo length.** 15 bars (1%) is the rule of thumb. For the 60-day-held Sleeve A, a 60-bar embargo would be more conservative — but at the cost of throwing away meaningful training data. Default 15.
5. **Trial count per path.** 100 trials × 45 paths × 1 backtest = 4,500 invocations. Versus walk-forward's 4,000. Confirm.
6. **CPCV runs only after walk-forward passes.** Default yes. Saves compute on dead sleeves.
7. **Cpcv_p25 threshold of 0 — too strict?** Loosening to "75% of paths positive" instead of "80% with p25 > 0" is an option. Default keeps both.
8. **Random-baseline within CPCV.** Currently spec'd at 1,000 random draws per path's test groups. Could be reduced to 500 to save compute (CPCV × random = expensive). Default 1,000.

## 12. Notes for the Phase 2 implementer

Notes that don't fit elsewhere but are useful for the engineer wiring `libs/optionsr_validate/cpcv.py`:

- **Group construction must be reproducible.** Hard-code the calendar boundaries in a JSON manifest checked into the repo (`experiments/sleeve_a/cpcv_groups_2020_2025.json`). Do not compute boundaries on the fly; computation drift across pandas/numpy versions has bitten this kind of work before.
- **Optuna seeding must include the path index.** Otherwise all 45 paths' Optuna runs use the same seed and explore the same trial sequence — inflating the apparent agreement. Use `seed = base_seed XOR path_index`.
- **Trade dedup across paths.** A trade entered in 2022-Q3 may appear in many paths' training sets and a few paths' test sets. The engine must avoid double-counting the same trade row in cross-path metric aggregation. Each per-path metric is computed independently from its OOS test groups; only the aggregate stats touch all paths.
- **CPCV vs walk-forward overlap.** A path's test groups may overlap with a walk-forward feature fold. That's expected and not a leak — each is its own evaluation. The two outputs are reported side by side, not combined.
- **Output volume.** 45 paths × ~50 trades/path = ~2,250 trade rows in the OOS aggregate. Manageable in pandas; no need for distributed processing at this size.
- **Logging cadence.** Print one line per completed path with `(path_id, n_trades, oos_sharpe, train_sharpe, runtime_sec)` so a long run is observable in the terminal/CI log without parquet inspection.
