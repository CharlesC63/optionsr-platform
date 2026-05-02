# Sleeve A — Data Spec

**Phase:** 1 (Research)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `experiments/sleeve_a/000_overview.md` — sleeve charter
- `experiments/sleeve_a/001_hypothesis.md` — hypothesis statement and universe definition
- `optionsr_logs/MASTER_LOG.md` decision 3 (data sources)
- `charles_tos_indicators_source.md` — indicator math
- `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.5 (legacy validation plan)
- `optionsr_logs/specs/sleeve_scan_designs.md` §1.3 (OLU) and §3 (Sleeve A scan)

---

## 1. Purpose

This document specifies the **exact** data the backtest engine must materialize before Sleeve A research can proceed. It is the contract between the data layer (Phase 2: `libs/optionsr_data/` adapters) and the backtest layer (Phase 2: `libs/optionsr_bt/`). It is also the contract between research (Massive) and live (UW + IBKR) — every column in this spec must be reproducible from both adapters with identical schema, even if the underlying values differ at the edges due to source differences.

If a column listed here is not produced by the data adapter, the backtest must fail to start. Silent fallback to a missing column is the kind of bug that produces meaningless backtest results.

## 2. Universe

### 2.1 Primary universe

- **SPY** + **top 100 single-name US optionable equities** ranked by trailing 12-month options ADV in contracts.
- Rebalance frequency: annual, on the first trading day of January, using December-31 ranks of the prior year.
- Static within each calendar year for backtest reproducibility.
- Universe membership is stored as a (symbol, year) lookup; the backtest engine only allows trades on (symbol, year) pairs in the membership.

### 2.2 OLU pre-filters (must pass each trading day to be eligible)

Per `optionsr_logs/specs/sleeve_scan_designs.md` §1.3:

| Filter | Threshold | Source (research) | Source (live) |
|---|---|---|---|
| Underlying ADV | ≥ 1.5M shares (20-day rolling) | Massive | IBKR |
| Underlying price | $10 ≤ close ≤ $1,500 | Massive bars | IBKR bars |
| Total options OI | ≥ 5,000 contracts | Massive options chain | UW |
| Options ADV | ≥ 1,000 contracts (20-day rolling) | Massive options chain | UW |
| ATM front-month spread | ≤ 5% of mid | Massive NBBO | UW |
| Earnings within 7 days | excluded | Massive earnings calendar | UW earnings calendar |
| Hard borrow / halt | excluded | n/a (research) | IBKR locate API |
| Index/ETF | flagged (SPY/QQQ/IWM bypass ADV gate) | static list | static list |

Backtest research uses Massive only; IBKR/UW columns are referenced for the live path but are not the research source of truth.

### 2.3 Date range

- **Backtest:** 2020-01-01 to 2026-01-01 (six years).
- **Walk-forward feature folds (4):** OOS quarters Q1-2024, Q2-2024, Q3-2024, Q4-2024 — each with the prior 252 bars as training. Detail in `004_walk_forward_design.md`.
- **Hold-out (untouched until final lock):** 2026-01-01 onward. The hold-out is locked away during all parameter tuning. It is consumed exactly once, at the final go/no-go review before live cutover.

The 2020-2026 window deliberately spans:
- COVID crash and recovery (Q1-Q2 2020).
- 2021 retail mania and high-IV regime.
- 2022 bear market / fastest Fed-tightening cycle in 40 years.
- 2023-2024 AI-driven trend regime.
- 2025 broader-market normalization.

This regime variance is essential for Gate 5 (multi-lookback ensemble validation) — a sleeve that only works in 2024 and dies in 2022 is an overfit sleeve.

## 3. Bar data

### 3.1 Daily bars (primary trend frame)

- Frequency: 1D, regular session aggregated (09:30:00–16:00:00 ET).
- Columns:
  - `symbol`
  - `bar_close_ts` — naive timestamp at the bar's close, ET, ISO-8601.
  - `open`, `high`, `low`, `close` — adjusted for splits and dividends.
  - `volume` — split-adjusted shares.
  - `vwap` — session VWAP.
  - `dollar_volume` = close × volume.
  - `is_session_open` — True for full sessions; False for half-days. Half-days are not excluded but are flagged.
- Source: Massive `bars/daily/{symbol}.parquet`.
- Adjustment policy: total-return-style adjustment (split + dividend) for indicator computation. **Unadjusted close** is also stored (`close_unadj`) for option pricing reconciliation.

### 3.2 15-minute bars (intraday entry refinement)

- Frequency: 15m, regular session bars only (no extended hours for v1; extended hours can be added in Phase 3 if 0DTE sleeve research demands it).
- Columns: same schema as daily bars; `bar_close_ts` is the 15-minute close timestamp.
- 26 bars per session: 09:30 – 09:45, ..., 15:45 – 16:00.
- Source: Massive `bars/15m/{symbol}.parquet`.
- Storage size estimate: ~26 bars × 252 days × 6 years × 101 names × ~80 bytes/row ≈ 320 MB raw, ~80 MB compressed parquet.

### 3.3 Bar quality flags

- `quality.gap_to_prior_close` — abs((open − prior close) / prior close). Bars with > 5% gap are flagged but not excluded; sleeve A logic itself excludes earnings within 7 days, so this is a sanity check.
- `quality.zero_volume` — flagged.
- `quality.is_imputed` — True if any missing field was forward-filled by the adapter.

The backtest must refuse to use any bar with `is_imputed=True` for entry; it may use it for indicator state continuation only with an audit log.

## 4. Indicator features (the seven TOS indicators)

Each indicator reimplementation lives in `libs/optionsr_core/indicators/`. Per `MASTER_LOG.md` decision 11, > 99% bar-by-bar parity with the TOS golden is required, and the parity gate (`libs/optionsr_safety/parity_gate.py`) refuses to start a live or live-shadow service if any indicator fails.

For the backtest, each indicator emits a **state snapshot** per (symbol, bar_close_ts) pair. The snapshot columns below are the **minimum** required by Sleeve A. Additional columns may be emitted for other sleeves.

### 4.1 Quant Pivots

Source: `charles_tos_indicators_source.md` §1. Math is volatility-adjusted % projections off period open.

| Column | Type | Description |
|---|---|---|
| `qp_period_open_W` | float | Weekly period open used for current bar |
| `qp_H1_W` | float | Weekly H1 = period_open + (aveUp/100) × period_open |
| `qp_H2_W` | float | Weekly H2 = period_open + ((aveUp + upSD)/100) × period_open |
| `qp_L1_W` | float | Weekly L1 |
| `qp_L2_W` | float | Weekly L2 |
| `qp_close_above_H1_W` | bool | close > qp_H1_W |
| `qp_period_open_M` | float | Monthly equivalent (Charles's current observation default) |
| `qp_H1_M`, `qp_H2_M`, `qp_L1_M`, `qp_L2_M` | float | Monthly H1/H2/L1/L2 |
| `qp_calc_period` | int | 30 (default) or 10 (Q/Y) |

Sleeve A scan uses `qp_close_above_H1_D` (daily H1) and `qp_close_above_pivot_W` (weekly close > weekly pivot). Both are derived deterministically from the columns above.

### 4.2 Momentum Continuation (MC)

Source: `charles_tos_indicators_source.md` §2. BB + MACD-histogram + volume confluence.

| Column | Type | Description |
|---|---|---|
| `mc_bb_upper_20_2` | float | 20-day SMA + 2σ |
| `mc_bb_lower_20_2` | float | 20-day SMA − 2σ |
| `mc_bb_mid_20` | float | 20-day SMA |
| `mc_macd_line` | float | EMA(12) − EMA(26) |
| `mc_macd_signal` | float | EMA(9) of MACD line |
| `mc_macd_hist` | float | macd_line − macd_signal |
| `mc_macd_hist_rising_3` | bool | macd_hist increased on each of the last 3 bars |
| `mc_vol_50_avg` | float | 50-bar volume SMA |
| `mc_vol_multiple_50` | float | volume / mc_vol_50_avg |

Sleeve A uses `mc_macd_hist > 0 AND mc_macd_hist_rising_3 == True`.

### 4.3 Reversal Signals

Source: `charles_tos_indicators_source.md` §3. HOLB / LOHB at 21-bar extremes. Less central to Sleeve A (used at the watch-list / management layer, not the entry layer).

| Column | Type | Description |
|---|---|---|
| `rev_holb_signal` | bool | High-of-low-bar swing turn detected |
| `rev_lohb_signal` | bool | Low-of-high-bar swing turn detected |
| `rev_extreme_window` | int | 21 (default) |

Sleeve A does not gate on reversal signals at entry. They are tracked because Sleeve A2 (bearish counterpart) will use them.

### 4.4 Ready Aim Fire (RAF)

Source: `charles_tos_indicators_source.md` §4. Multi-stochastic sequencer with TEMA-state ADX filter and Fisher transform.

| Column | Type | Description |
|---|---|---|
| `raf_k1` | float | Stoch(5, 3) %K |
| `raf_k2` | float | Stoch(8, 5) %K |
| `raf_k3` | float | Stoch(17, 5) %K |
| `raf_tema_adx` | float | TEMA-smoothed ADX |
| `raf_fisher` | float | Fisher transform of normalized stoch |
| `raf_state` | enum {READY, AIM, FIRE_LONG, FIRE_SHORT, NEUTRAL} | State machine output |

Sleeve A uses `raf_state ∈ {AIM, FIRE_LONG}`.

### 4.5 10x Bars

Source: `charles_tos_indicators_source.md` §5. DMI/ADX trend-state candle painter.

| Column | Type | Description |
|---|---|---|
| `tx_di_plus` | float | DMI +DI |
| `tx_di_minus` | float | DMI −DI |
| `tx_adx` | float | ADX |
| `tx_state` | enum {STRONG_UP, STRONG_DOWN, NEUTRAL_YELLOW} | Color regime |
| `tx_volume_dot` | bool | True if volume ≥ 1.5× 20d-SMA(volume) |

Sleeve A uses `tx_state == STRONG_UP`.

### 4.6 Hi/Lo Pro

Source: `charles_tos_indicators_source.md` §6. Multi-threshold StochasticFull with 10 OB / 10 OS levels.

| Column | Type | Description |
|---|---|---|
| `hilo_stoch_14` | float | StochasticFull length 14 |
| `hilo_stoch_28` | float | StochasticFull length 28 |
| `hilo_ob_band` | int | 0..10 — overbought-band ladder |
| `hilo_os_band` | int | 0..10 — oversold-band ladder |
| `hilo_preset` | str | Per-timeframe preset name |

Sleeve A uses `hilo_stoch_14 > 50 AND hilo_stoch_14 > hilo_stoch_28`.

### 4.7 Squeeze Ultra (and Ideal Squeeze composite)

Source: `charles_tos_indicators_source.md` §7. Graduated TTM squeeze + Ideal Squeeze composite (EMA8>13>21 stacked AND sloping AND squeezeType==2).

| Column | Type | Description |
|---|---|---|
| `ema_8`, `ema_13`, `ema_21`, `ema_34`, `ema_55`, `ema_89` | float | The 6 EMAs of the stack |
| `ema_8_slope_5`, `ema_13_slope_5`, ..., `ema_89_slope_5` | float | 5-bar slope (linear regression) of each EMA |
| `ema_stack_aligned_long` | bool | EMA8 > EMA13 > EMA21 > EMA34 > EMA55 > EMA89 |
| `ema_stack_short3_long` | bool | EMA8 > EMA13 > EMA21 (short stack only) |
| `ema_stack_all_sloping_up` | bool | All six slopes > 0 |
| `sq_squeeze_level` | enum {NONE, L1, L2, L3} | Tightness: BB inside KC at 1.0/1.5/2.0 ATR |
| `sq_squeeze_fired` | bool | Transitioned out of squeeze on this bar |
| `sq_ideal_long` | bool | ema_stack_short3_long AND ema_stack_all_sloping_up AND sq_squeeze_level == L2 |

Sleeve A primary gate is `ema_stack_aligned_long AND ema_stack_all_sloping_up`. The Ideal Squeeze (`sq_ideal_long`) is one of the six TOS confluence checks.

## 5. Trend ensemble features (multi-lookback)

Per `MASTER_LOG.md` critical rule 6: **No single-lookback signal goes live.** Trend lookbacks: [10, 20, 60, 120, 252].

For each lookback L ∈ {10, 20, 60, 120, 252}, the engine computes:

| Column | Type | Description |
|---|---|---|
| `trend_ret_L` | float | log(close / close[-L]) — return over the lookback |
| `trend_std_L` | float | Rolling std of daily log returns over L bars |
| `trend_score_L` | float | trend_ret_L / (trend_std_L × sqrt(L)) — Sharpe-like trend score |
| `trend_score_L_z` | float | z-score of trend_score_L over a rolling 252-day window per symbol |
| `trend_score_L_positive` | bool | trend_score_L > 0 |

Ensemble columns:

| Column | Type | Description |
|---|---|---|
| `trend_ensemble_score` | float | Mean of trend_score_L_z across L ∈ {10, 20, 60, 120, 252} |
| `trend_ensemble_agree_count` | int | Count of L for which trend_score_L > 0 (0..5) |
| `trend_ensemble_agree_strong` | bool | trend_ensemble_agree_count ≥ 4 |
| `trend_ensemble_signed` | int | +1 if all 5 positive, −1 if all 5 negative, 0 otherwise |

Sleeve A scan gate: `trend_ensemble_agree_count ≥ 4`. If only 3 of 5 agree, candidate is parked in the watch list per `000_overview.md` §8 gate 6.

## 6. Options chain features

For each symbol per trading day, the engine pulls an options chain snapshot at the EOD timestamp.

### 6.1 Chain snapshot schema

| Column | Type | Description |
|---|---|---|
| `symbol` | str | Underlying |
| `bar_close_ts` | timestamp | Bar close at which the snapshot is taken |
| `expiry` | date | Option expiry |
| `dte` | int | Days to expiration on bar_close_ts |
| `strike` | float | Strike price |
| `right` | enum {C, P} | Call or put |
| `bid`, `ask`, `mid` | float | NBBO bid/ask and mid = (bid + ask) / 2 |
| `last` | float | Last trade |
| `volume` | int | Day's contract volume |
| `open_interest` | int | OI as of prior session close |
| `iv` | float | Implied vol (Massive's surface) |
| `delta`, `gamma`, `theta`, `vega`, `rho` | float | Greeks at the bar_close_ts |
| `spread` | float | ask − bid |
| `spread_pct_mid` | float | spread / mid |
| `is_quotable` | bool | bid > 0 AND ask > 0 AND spread_pct_mid ≤ 0.10 |

### 6.2 Sleeve A structure-selection columns (derived)

For each candidate entry, the engine selects the option contract per the rules in `003_backtest_design.md` §6. Derived columns stored on the trade row:

| Column | Type | Description |
|---|---|---|
| `entry_structure` | enum {LONG_CALL_ATM, LONG_CALL_50D, DEBIT_VERTICAL_30_50} | Selected structure |
| `entry_dte` | int | DTE at entry |
| `entry_strike_long` | float | Long-leg strike |
| `entry_strike_short` | float (nullable) | Short-leg strike if vertical |
| `entry_debit` | float | Net debit paid |
| `entry_iv_30d_pct` | float | 30d IV percentile (Massive's IV surface) |

### 6.3 30d IV percentile

A common feature; computed once per (symbol, bar_close_ts):

| Column | Type | Description |
|---|---|---|
| `iv30_today` | float | 30d ATM IV |
| `iv30_pct_252` | float | Percentile rank of iv30_today within trailing 252 bars |
| `iv30_pct_504` | float | Percentile rank within trailing 504 bars |

Sleeve A uses `iv30_pct_252` — under 60 prefers long calls; 60–80 prefers debit verticals; above 80 prefers calendar/diagonal (deferred to Phase 3 in v1, since calendars need a separate engine path).

### 6.4 Index option carve-out

SPY uses a parallel column set (`spy_*`) for the same metrics. SPX is **not** in scope for Sleeve A (it's an 0DTE-sleeve underlying, not a swing-trend underlying).

## 7. Calendar and event data

### 7.1 Earnings calendar

| Column | Type | Description |
|---|---|---|
| `symbol` | str | Underlying |
| `earnings_date` | date | Confirmed earnings date |
| `earnings_time` | enum {BMO, AMC, UNCONFIRMED} | Before market / after market / unconfirmed |
| `is_within_7d` | bool | Computed per query date |

Sleeve A excludes any entry where `is_within_7d == True` (per `sleeve_scan_designs.md` §3 parent-universe rule and `OptionsUltra` §17 rules).

### 7.2 Macro calendar (regime context)

| Column | Type | Description |
|---|---|---|
| `event_date` | date | FOMC, CPI, NFP, GDP, retail sales |
| `event_type` | enum |  |
| `severity` | enum {HIGH, MEDIUM, LOW} | Static per event type |

Sleeve A does **not** gate on the macro calendar at entry. The Regime Agent uses these for HMM regime fits.

### 7.3 Index regime features

| Column | Type | Description |
|---|---|---|
| `spx_close` | float | SPX session close |
| `spx_50d_above_200d` | bool | 50d SMA > 200d SMA |
| `vix_close` | float |  |
| `vix_above_30_5d` | bool | VIX > 30 sustained 5+ trading days |
| `regime_state` | enum {RISK_ON, NEUTRAL, RISK_OFF} | HMM output (Phase 2; placeholder static rule until then: `RISK_OFF if vix_above_30_5d OR not spx_50d_above_200d else RISK_ON`) |

Sleeve A pauses if `regime_state == RISK_OFF` per `008_kill_conditions.md`.

## 8. Storage layout (Phase 2 implementation note)

| Path | Format | Partitioning |
|---|---|---|
| `data/bars/daily/{symbol}.parquet` | parquet | per symbol |
| `data/bars/15m/{symbol}.parquet` | parquet | per symbol |
| `data/indicators/{indicator}/{symbol}.parquet` | parquet | per symbol per indicator |
| `data/options/chain/{symbol}/{date}.parquet` | parquet | per symbol per date |
| `data/calendar/earnings.parquet` | parquet | flat |
| `data/calendar/macro.parquet` | parquet | flat |
| `data/regime/index.parquet` | parquet | flat |

All written by the Phase 2 data adapter from Massive responses, schema-versioned (`schema_version` column), and content-hashed (`content_hash` column on the file metadata) to ensure reproducibility. The backtest engine refuses to start if any expected file is absent or the schema_version does not match the engine's expected version.

## 9. Live-data parity table

When live shadow / live mode is on, the engine reads identical schema from the live adapter (UW + IBKR). Differences:

| Column | Research (Massive) | Live (UW + IBKR) |
|---|---|---|
| `mid` | computed from NBBO | computed from IBKR live quotes |
| `iv` | Massive's surface | UW's surface |
| `delta`, `gamma`, etc. | Massive's Greek calc | IBKR's Greeks |
| `regime_state` | HMM fit on history | HMM with rolling re-fit weekly |
| `vol_multiple_50` | EOD final | Updated intraday from IBKR feed |

Schema is identical; values may differ. Reconciliation is the Monitor Agent's job (`OptionsR_Rebuild_Master_Plan_v2.md` §3).

## 10. Acceptance tests for the data layer

Before Phase 2 backtest work proceeds, the data layer must pass:

1. **Universe membership reproducibility.** Re-run universe rank on Dec-31-2023 — produces identical 101-symbol set as the locked file.
2. **Bar coverage.** For every (symbol, year) pair in membership, ≥ 95% of trading days have a non-imputed daily bar.
3. **Indicator parity.** All 7 indicators: > 99% bar-by-bar parity with TOS golden across 5 spot-check symbols (per `MASTER_LOG.md` 2026-04-30 22:50 entry).
4. **Chain reconstruction.** For 5 spot-check (symbol, date) pairs, the chain snapshot matches a Massive API live re-pull within 0.5% of mid (allows for adapter version drift).
5. **Earnings calendar correctness.** Spot-check 50 earnings dates against the SEC EDGAR confirmed dates; ≥ 99% match.
6. **No look-ahead.** Indicator and ensemble features at bar T are computed only with bars ≤ T. CI test passes a "future shadow" check that injects a NaN for any t > T values and asserts identical output.

If any of these fail, the data layer is not ready and the backtest does not start.

## 11. Open questions Charles must close

1. **Universe top-N.** 100 vs 200. The trade-off: 200 wider regime coverage but doubles the storage and compute for the chain snapshots. Recommend 100 for v1 and revisit at Phase 3.
2. **Adjusted vs unadjusted bars for indicator computation.** Spec is adjusted. Confirm.
3. **15-minute bar coverage for the full 6-year window.** Massive may have a shorter intraday history for some smaller names; if so, exclude those names from the entry-refinement step rather than excluding them entirely.
4. **Macro-event treatment.** Sleeve A does not gate on macro events. Should it? Recommend no for v1 (the Regime Agent's regime_state already absorbs macro-driven shifts).
5. **IV surface choice.** Massive's surface vs computed-from-NBBO. Spec says Massive's. Confirm.
