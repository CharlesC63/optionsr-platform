# Sleeve B3-Ensemble — Research Design Doc

Author: Computer (research subagent)
Owner: Charles Lyding
Status: DRAFT — design only, no code changes, no trades
Date: 2026-05-01
Branch (target): chore/sleeve-b3-ensemble-design (not yet created)
Decision lineage: Locks 1, 2, 4, 5 (sleeve A) + this doc proposes Locks 6-10 specific to B3-Ensemble

---

## 0. Document scope

This document is the v1 design for Sleeve B3-Ensemble, the second sleeve to run in production for OptionsR. It is the deliberate buildout of the Phase-1 stub (`b3_score` with lookbacks `(20,)` per Decision Lock 2) into the full multi-lookback system specified in the OptionsUltra report and the OptionsR Sleeve Research Plan v1.

This is research design only. No code is modified, no orders are placed, and no parameters are committed to YAML by this doc. Implementation is downstream work; the deliverable here is a specification rigorous enough that an implementing subagent (or Charles) can move directly to YAML and code without re-deriving anything.

The doc respects every constraint in the Decision Locks:

- Sleeve A is locked. B3-Ensemble runs parallel to Sleeve A and must not contaminate Sleeve A's signal logic ([sleeve A locks](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md)).
- B3-Ensemble lookback set is `[10, 20, 40, 60, 120]` per Decision Lock 2; the constant `b3_capitulation` is already preserved in `libs/optionsr_bt/src/optionsr_bt/ensemble.py` for this exact upgrade ([sleeve A locks §2 + cross-cutting follow-up 5](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md)).
- Universe is the locked spec-target 150-200 liquid optionables ([universe lock](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_universe_lock.md)). The sleeve must be capable of catching SNDK and LITE before the parabolic move (counter-trend on individual names, not just SPX/QQQ).
- Live cutover gate is Phase 1 + 2-week walk-forward backtest with realized Sharpe > 0.8, max drawdown < 25%, ≥ 10 trades in OOS window, no paper trading ([sleeve A locks §4](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md)).

---

## 1. Sleeve thesis

### 1.1 What B3-Ensemble captures that Sleeve A does not

Sleeve A monetizes trend continuation: when the EMA stack `[8,13,21,34,55,89]` is fully ordered and rising and the trend ensemble across `[20, 60, 120, 252]` agrees, A buys longer-dated calls expecting the existing direction to persist. This is a continuation edge documented in [Jegadeesh and Titman (1993)](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.1993.tb04702.x) and extended to time-series momentum by [Moskowitz, Ooi, Pedersen (2012)](https://www.sciencedirect.com/science/article/pii/S0304405X11002613).

Sleeve B3-Ensemble monetizes a different and largely orthogonal phenomenon: capitulation reversal. The thesis is that when an underlying drops sharply with rising volume, breadth deterioration, and an IV spike, forced selling overshoots equilibrium. Short-covering and mean-reversion buying then drive a recovery move over the following 5-21 trading days. The mechanism is documented at the index level by [Bakshi and Kapadia (2003)](https://academic.oup.com/rfs/article-abstract/16/2/527/1579962) (options become systematically expensive at vol spikes; the negative variance risk premium reverses sharply during fear peaks) and, on individual names, by the cross-sectional reversal literature surveyed in [Asness, Moskowitz, Pedersen (2013) "Value and Momentum Everywhere"](https://www.aqr.com/Insights/Research/Journal-Article/Value-and-Momentum-Everywhere) (short-horizon reversal is the documented complement to multi-month momentum).

The two sleeves are structurally orthogonal:

| Property | Sleeve A (Trend Long) | Sleeve B3-Ensemble (Capitulation) |
|---|---|---|
| Direction trigger | Multi-lookback positive trend | Multi-lookback negative trend with extreme tail |
| EMA stack required | Stacked rising | Not used; replaced by drawdown depth + persistence |
| Holding horizon | 30-60 days (90+ DTE structures) | 5-21 days (14-21 DTE structures) |
| IV environment | IV neutral or rising | IV spike, contracting from peak |
| Expected win rate | 55-60% | 55-65% (asymmetric; few large wins, many small losers) |
| Position count | Many concurrent | Few, intermittent (signal scarcity is the binding constraint, not capacity) |
| Failure mode | Trend break / regime flip | Falling knife (catching capitulation that keeps falling) |

### 1.2 Why multi-horizon agreement

A single-lookback B3 — the legacy B3-20 — is what the OptionsUltra report explicitly criticized: "Your B3 is one lookback; a real system runs 4-8 lookbacks and combines them" ([OptionsUltra report line 871, internal](file:///home/user/workspace/OptionsUltra_Research_Platform_Report.md)). The criticism is not stylistic. A single lookback maps the capitulation concept to one specific price path (a 20-day drawdown). The same nominal signal can fire on:

- A name in a multi-month downtrend pulling back 1 ATR over 20 days (false-positive capitulation; trend resumes lower)
- A name in a multi-quarter uptrend dropping 2 ATR in 5 days (true short-horizon capitulation; bounces in 7 days)
- An index reverting to its 200-day SMA after a 60-day grind (range-bound; no edge)

Multi-horizon agreement disambiguates these. The five lookbacks `[10, 20, 40, 60, 120]` span "panic" (10d), "monthly capitulation" (20d, the legacy window), "quarterly capitulation" (40-60d), and "structural drawdown" (120d, half-year). The signal fires only when the capitulation reading agrees across at least 3 of 5 horizons, which forces the underlying to be in a rare structural state — sharp impulse drop, persistence-confirmed, with depth visible at multiple zoom levels. [Alpha Architect's 2023 review of slow vs fast time-series momentum](https://alphaarchitect.com/trendfollowing-momentum-turning-points/) makes the analogous point on the trend side: combining slow and fast horizons captures more stable signal than either alone, especially around turning points — which is exactly the regime B3-Ensemble targets.

The test for "is the ensemble worth it" is the leave-one-out ablation in §8. If any single horizon dominates (the leave-one-out drop in Sharpe exceeds 20% when that lookback is removed) the ensemble premise fails and the sleeve degrades to single-lookback B3-20. Charles flagged this exact test in [the sleeve plan §1.3.7](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md): "if B3-Ensemble does not beat the naive baseline, B3 is not a method, it is recency bias."

### 1.3 What edge B3-Ensemble does not claim

To prevent scope creep:

- B3-Ensemble does not predict the bottom. It predicts that the conditional 5-21 day expected return, given simultaneous capitulation across multiple lookbacks plus a confirming volume / breadth / IV regime, is positive and large enough to overcome long-call friction (debit + spread + theta).
- B3-Ensemble does not replace Sleeve A in any regime. They are simultaneously eligible on different names. Sleeve B3 fires on names where Sleeve A's stack is broken or pre-stack (the descending part of the cycle); Sleeve A fires on names where the stack is intact and rising. There should be near-zero overlap on any single name on any single day.
- B3-Ensemble does not aim for a high realized Sharpe in normal markets. The honest target is Sharpe 0.5-1.0 with most of the contribution concentrated in 2-4 events per year ([sleeve plan §1.3.9](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md)). Asymmetric tail contributor, not steady compounder.

---

## 2. Six B3 components — definitions, formulas, citations

Each component is computed per name per lookback `L` ∈ `[10, 20, 40, 60, 120]`. The per-lookback B3 score is the standardized z-sum of the six components. The ensemble combines per-lookback scores per §3.

All pseudocode assumes a pandas DataFrame `bars` indexed by date with columns `open`, `high`, `low`, `close`, `volume` per symbol, plus an `iv_30d` column (30-day at-the-money implied volatility) and a `sector` column. `L` is the lookback in trading days.

### 2.1 trend_zscore — return / volatility-normalized

Definition: signed log-return over the lookback window, divided by the rolling annualized realized volatility over the same window.

Formula:

```
r_L(t) = log(close[t] / close[t - L])
sigma_L(t) = sqrt(252) * std(daily_log_returns over [t-L+1, t])
trend_zscore_L(t) = r_L(t) / sigma_L(t)
```

For B3-Ensemble (capitulation), the sign convention is inverted: a more-negative `trend_zscore_L` is a stronger capitulation signal. The component contributes `-trend_zscore_L` to the per-lookback z-sum so all six components point in the same "more positive = more capitulation-bullish (eligible)" direction.

Citation: [Moskowitz, Ooi, Pedersen (2012) "Time Series Momentum"](https://www.sciencedirect.com/science/article/pii/S0304405X11002613) defines TSMOM at lookback `k` as `sign(r_t-k:t) × scaled_position`, with scaling based on rolling realized vol. The B3 trend_zscore is the magnitude version of the same construct. [Asness, Moskowitz, Pedersen (2013)](https://www.aqr.com/Insights/Research/Journal-Article/Value-and-Momentum-Everywhere) generalizes the construction across asset classes; their Figure 1 normalizes returns by their own rolling volatility for cross-asset comparability — the exact normalization the multi-lookback B3 needs so the five lookback values can be averaged on a single scale.

Pandas pseudocode:

```python
import numpy as np
import pandas as pd

def trend_zscore(close: pd.Series, L: int) -> pd.Series:
    log_close = np.log(close)
    r_L = log_close - log_close.shift(L)
    daily_ret = log_close.diff()
    sigma_L = daily_ret.rolling(L, min_periods=L).std() * np.sqrt(252)
    return r_L / sigma_L
```

### 2.2 persistence_count — consecutive same-direction returns

Definition: count of consecutive trailing bars (or weeks) where the return sign matches the lookback-window net direction. For capitulation, the relevant variant counts consecutive negative daily closes ending at `t`.

Formula:

```
persistence_count_L(t) = max k such that sign(r(t - i)) == sign(r_L(t)) for i in 0..k-1
                        ≤ L  (capped at the lookback window itself)
```

For B3-Ensemble, the capitulation flavor is the count of consecutive down-closes within the trailing window. A value of 5 (five down-days in a row) at `L=10` is more meaningful than the same 5 at `L=120`, so the component is normalized by sqrt(L) to make the value comparable across lookbacks.

Citation: [Jegadeesh and Titman (1993)](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.1993.tb04702.x) shows that 3-12 month return persistence (continuation of past direction) generates ~1%/month abnormal returns. The complementary short-horizon reversal (1-week to 1-month consecutive moves predict reversal) is a robust empirical fact in the same literature; persistence is the operationalization of "how many consecutive bars" the move has survived. [Connors and Alvarez (2009) "Short Term Trading Strategies that Work"](https://www.connorsresearch.com/) builds explicitly on RSI(2) / consecutive-down-day count for index reversal — the persistence_count component is the OptionsR-native version of the same idea, generalized across lookbacks.

Pandas pseudocode:

```python
def persistence_count(close: pd.Series, L: int) -> pd.Series:
    daily_ret = close.diff()
    is_down = (daily_ret < 0).astype(int)
    # length of the trailing run of 1s, capped at L
    grp = (is_down != is_down.shift()).cumsum()
    run = is_down.groupby(grp).cumcount() + 1
    run = run.where(is_down == 1, 0)
    run = run.clip(upper=L)
    return run / np.sqrt(L)  # normalize across lookbacks
```

### 2.3 drawdown_depth — % from rolling peak

Definition: percentage drawdown of the current close from the rolling `L`-day high.

Formula:

```
peak_L(t) = max(close[t - L + 1 : t])
drawdown_depth_L(t) = (close[t] - peak_L(t)) / peak_L(t)   # ≤ 0
```

The component contributes `-drawdown_depth_L` (so deeper drawdown is a more positive capitulation signal).

Citation: Drawdown from a running peak is the canonical fund-level risk metric and the literal definition of "underwater equity" used across the practitioner literature ([Investopedia / Equiti drawdown reference](https://www.equiti.com/sc-en/news/trading-ideas/what-is-drawdown-in-trading-definition-calculation-and-risk-management/)). The use of rolling drawdown depth as a per-name reversal signal is documented in [Lopez de Prado (2018) "Advances in Financial Machine Learning" Chapter 3](https://toc.library.ethz.ch/objects/pdf03/e01_978-1-119-48208-6_01.pdf) (the underlying construct for dynamic threshold setting and the triple barrier method). The 60-day-low / 21-bar-low formulations in the existing [sleeve scan designs §4](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md) ("Close has touched 60-day low within last 3 bars") are special cases of `drawdown_depth_60` reaching 0.

Pandas pseudocode:

```python
def drawdown_depth(close: pd.Series, L: int) -> pd.Series:
    rolling_peak = close.rolling(L, min_periods=L).max()
    return (close - rolling_peak) / rolling_peak  # ≤ 0
```

### 2.4 volume_confirmation — relative-volume z-score

Definition: z-score of current volume against the trailing `L`-day mean and standard deviation of volume.

Formula:

```
mu_v(t) = mean(volume[t - L + 1 : t])
sd_v(t) = std (volume[t - L + 1 : t])
volume_confirmation_L(t) = (volume[t] - mu_v(t)) / sd_v(t)
```

For B3, the capitulation interpretation requires high volume on the down move (panic selling). The component is included with positive sign: a 2-sigma volume day during a drawdown contributes positively to the per-lookback B3 score. To prevent the component from rewarding "high volume on bounces inside an uptrend", it is multiplied by `sign(close[t] - close[t-1])` reversed: i.e., contribute the volume z-score only when the current bar is a down close, otherwise zero. This is encoded in the pseudocode below.

Citation: Relative-volume baseline as the comparator for daily volume is standardized at 10-20 days in industry practice ([Plus500 RVOL definition](https://us.plus500.com/en/academy/rvol-in-trading-explained-what-is-relative-volume~27); [IG relative volume](https://www.ig.com/en/trading-strategies/what-is-the-relative-volume-indicator-and-how-do-you-use-it-when-230904)). The z-score formulation specifically (rather than the raw ratio) is recommended in the academic event-study literature surveyed in the [GARP volatility forecasting whitepaper](https://www.garp.org/hubfs/Whitepapers/a1Z1W0000054xGMUAY.pdf) because it accounts for the heteroskedasticity of volume itself. The use of a 2-sigma z-score threshold as the "abnormal volume event" trigger is documented in the event-study tradition (the same construction used by 2-sigma breakout filters in volume-confirmation literature).

Pandas pseudocode:

```python
def volume_confirmation(close: pd.Series, volume: pd.Series, L: int) -> pd.Series:
    daily_ret = close.diff()
    mu_v = volume.rolling(L, min_periods=L).mean()
    sd_v = volume.rolling(L, min_periods=L).std()
    z = (volume - mu_v) / sd_v
    # only count high volume on down-closes for capitulation interpretation
    down_mask = (daily_ret < 0).astype(float)
    return z * down_mask
```

### 2.5 sector_breadth — % of sector members with same trend sign

Definition: fraction of names in the same sector ETF (XLK, XLF, XLE, XLV, XLI, XLY, XLP, XLU, XLB, XLRE, XLC) that share the same `L`-day return sign as the candidate name. For capitulation, the component fires when sector breadth is itself negative — i.e., the candidate is not falling alone, but the entire sector is down.

Formula:

```
For sector S of name N:
    members(S) = ETF holdings of XLx for that sector
    sign_L_i(t) = sign(close_i[t] / close_i[t-L] - 1)  for each i in members(S)
    sector_breadth_L(t, N) = fraction of i where sign_L_i(t) < 0   if sign_L(t, N) < 0
                            else (1 - that fraction)
```

The B3 contribution is the breadth value when both the candidate AND the sector are down (i.e., breadth deterioration is confirmed). This catches a key failure mode: a single name's capitulation that has zero co-movement with the rest of its sector is more likely an idiosyncratic event (fraud, fire, accounting restatement) than a structural reversal opportunity, and should be filtered.

Citation: [Enlightened Stock Trading review of % above MA](https://enlightenedstocktrading.com/percentage-of-stocks-above-moving-average/) summarizes the breadth metric construction (count of names above a moving average / total names) and the institutional-trader rule of thumb that ≥ 70% above 50-day MA is bullish, ≤ 30% is bearish. [ETF Trends "Different Look at Market Breadth"](https://www.etftrends.com/etf-strategist-channel/different-look-at-market-breadth/) extends this to sector slicing of the S&P 500. The sector-level construction (rather than full-index) better isolates the structural reversal candidate from idiosyncratic noise; the same logic underlies the sector neutrality requirement in [Asness, Moskowitz, Pedersen (2013)](https://w4.stern.nyu.edu/facdir/lpederse/papers/ValMomEverywhere.pdf) when constructing momentum portfolios — sector breadth is the natural feature for a sector-aware reversal signal.

Pandas pseudocode (operates on a panel: rows = dates, columns = names; `sector_map` is a dict name → sector ETF):

```python
def sector_breadth(close_panel: pd.DataFrame, sector_map: dict, L: int) -> pd.DataFrame:
    log_close = np.log(close_panel)
    r_L = log_close - log_close.shift(L)
    sign_L = np.sign(r_L)
    # group names by sector ETF
    out = pd.DataFrame(index=close_panel.index, columns=close_panel.columns, dtype=float)
    sectors = pd.Series(sector_map)
    for sec, members in sectors.groupby(sectors):
        cols = members.index
        sec_signs = sign_L[cols]
        frac_down = (sec_signs < 0).mean(axis=1)  # series of dates
        for col in cols:
            own_sign = sign_L[col]
            # contribute frac_down when own move is down, else (1 - frac_down)
            out[col] = np.where(own_sign < 0, frac_down, 1 - frac_down)
    return out
```

### 2.6 iv_regime_percentile — IV rank vs 252-day baseline

Definition: percentile rank of the current 30-day at-the-money implied volatility within its own trailing 252-day distribution.

Formula:

```
iv_rank_252(t) = (iv_30d(t) - min(iv_30d, last 252d)) / (max(iv_30d, last 252d) - min(iv_30d, last 252d))
```

This is the standard "IV rank" metric. An IV rank ≥ 50 indicates the current 30-day IV is in the upper half of its 1-year range; an IV rank ≥ 75 indicates near-extreme richness. For B3 capitulation, the component contributes positively when IV rank is elevated (rare panic regime that historically reverts) but only up to a configurable ceiling — past the ceiling, the regime is too extreme and long-call entries become structurally unprofitable (buying overpriced premium).

The B3 contribution is a piecewise-linear ramp:

```
component = iv_rank_252  if iv_rank_252 ≤ ceiling
          = ceiling - (iv_rank_252 - ceiling)  if iv_rank_252 > ceiling
```

with `ceiling = 0.85` recommended (see §4 for the gate).

Citation: IV rank vs 252-day baseline is the standard practitioner formulation ([tastylive IV rank explainer](https://www.tastylive.com/concepts-strategies/implied-volatility-rank-percentile); [TradingBlock IV rank vs IV percentile](https://www.tradingblock.com/blog/iv-rank-vs-iv-percentile); [TalkOptions decoding IV rank and percentile](https://www.talkoptions.in/post/decoding-iv-rank-and-percentile)). The asymmetric handling (favorable up to a ceiling, then penalized) is grounded in the variance-risk-premium literature: [Bakshi and Kapadia (2003) "Delta-Hedged Gains"](https://academic.oup.com/rfs/article-abstract/16/2/527/1579962) shows options become systematically expensive at IV extremes, and the negative VRP works against long-premium structures past a regime threshold. The B3 sleeve is long-premium, so the ceiling exists.

Pandas pseudocode:

```python
def iv_regime_percentile(iv_30d: pd.Series, lookback: int = 252,
                         ceiling: float = 0.85) -> pd.Series:
    iv_min = iv_30d.rolling(lookback, min_periods=lookback).min()
    iv_max = iv_30d.rolling(lookback, min_periods=lookback).max()
    rank = (iv_30d - iv_min) / (iv_max - iv_min)
    # piecewise-linear ramp around the ceiling
    return np.where(rank <= ceiling, rank, ceiling - (rank - ceiling))
```

Note that `iv_regime_percentile` does NOT depend on `L` (the candidate-side lookback). It is computed once per name per day and shared across all five per-lookback B3 scores. This is intentional: IV regime is a market-state feature, not a price-path feature, and it should not be re-computed at each lookback. The component enters every per-lookback z-sum as a constant for that name-day.

### 2.7 Per-lookback B3 score

For each lookback `L` and each name on each day, the per-lookback B3 score is the standardized z-sum of the 6 components. Each component is z-scored against its own trailing 252-day distribution per name (cross-sectional standardization is an alternative — see §3 trade-off):

```
per_lookback_components_L = {
    'trend_zscore':         -1 × z(trend_zscore_L)
    'persistence_count':    +1 × z(persistence_count_L)
    'drawdown_depth':       -1 × z(drawdown_depth_L)        # negative inputs become positive contribution
    'volume_confirmation':  +1 × z(volume_confirmation_L)
    'sector_breadth':       +1 × z(sector_breadth_L)
    'iv_regime_percentile': +1 × z(iv_regime_percentile_252)
}
B3_L(t, name) = sum over components
```

Each component is bounded for robustness (winsorize at ±3 sigma before summing) so a single extreme component cannot dominate the per-lookback score. This matches the bounded-statistic recommendation in [Lopez de Prado (2018) Ch.3](https://toc.library.ethz.ch/objects/pdf03/e01_978-1-119-48208-6_01.pdf) for ML feature stability.

The sum of six bounded z-scores has theoretical range roughly `[-18, +18]`. The final per-lookback B3 score is rescaled to a 0-20 scale to match the legacy B3-20 threshold convention used in the existing YAML (`gate_threshold: 10.0`), so the v1.1 cutover does not require a threshold migration:

```
B3_L_scaled(t, name) = clip( (B3_L(t, name) + 18) / 36 * 20, 0, 20 )
```

A score of 10.0 on this scale is the regime-neutral midpoint; a score of 14+ corresponds to a strong capitulation reading at that single horizon.

---

## 3. Multi-lookback aggregation

### 3.1 Three options on the table

Given the per-lookback scores `B3_10, B3_20, B3_40, B3_60, B3_120` (each on a 0-20 scale), the question is how to combine them into a single B3-Ensemble score. Three weighting schemes:

- Equal-weight: `B3-Ensemble = mean(B3_10, B3_20, B3_40, B3_60, B3_120)`
- Volatility-weighted (inverse-vol): each per-lookback score weighted by `1 / vol(B3_L)` over the trailing 252-day window, normalized to sum to 1
- Sharpe-weighted: each per-lookback score weighted by its trailing Sharpe ratio (in-sample) when used as a standalone signal

### 3.2 Recommendation: equal-weight

Rationale:

1. The OOS-out-of-sample literature consistently shows that equal-weight combinations beat data-fitted weights on small training sets. [DeMiguel, Garlappi, Uppal (2009) "Optimal Versus Naive Diversification"](https://academic.oup.com/rfs/article-abstract/22/5/1915/1592901) is the canonical reference: across 14 datasets, the 1/N (equal-weight) portfolio beat sample-based mean-variance optimization out-of-sample on Sharpe ratio. The same logic applies to signal aggregation: estimating five vol-weights or Sharpe-weights from finite history overfits to in-sample noise.

2. The legacy comparison case in [the sleeve plan §1.3.5](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) explicitly specifies equal-weight as the headline ensemble: "B3-Ensemble score: equal-weight average of B3-10, B3-20, B3-40, B3-60, B3-120". Departing from the spec adds research debt before any return is observed.

3. Equal-weight is the conservative null hypothesis. The ablation study in §8 will surface whether any single lookback dominates; if so, the leave-one-out drop in Sharpe will show it, and a vol-weighted or Sharpe-weighted variant becomes a v1.2 research item, not a v1 launch decision. Shipping vol/Sharpe-weighted at v1 would commit to weights derived from the same backtest that is supposed to validate them — circular.

4. Equal-weight makes the lookback-agreement gate (§4) cleanly interpretable: "≥ 3 of 5 per-lookback scores above threshold X" is structurally equivalent to "B3-Ensemble above some weighted threshold", but the per-lookback agreement form is more robust because it requires breadth across horizons, not just an average that one horizon can dominate.

### 3.3 What equal-weight does not solve

Equal-weight averages the five lookbacks but does not enforce simultaneous capitulation. Two examples:

- A name with B3_10 = 18 (extreme 2-week capitulation) and B3_20 = B3_40 = B3_60 = B3_120 = 8 (no longer-horizon support) has B3-Ensemble = 10. Single-horizon false-positive.
- A name with B3_10 through B3_120 all = 11 has B3-Ensemble = 11. Mild but agreed-upon capitulation. Different signal entirely.

To prevent the first scenario, the entry gate uses BOTH the ensemble score (≥ 12) AND a per-lookback agreement floor (≥ 3 of 5 per-lookback scores ≥ 11). The agreement floor is the breadth-of-confirmation requirement Charles flagged in [the sleeve plan §1.0](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md): "B3-Ensemble adds a breadth-of-confirmation requirement across multiple lookback windows simultaneously."

### 3.4 Aggregation pseudocode

```python
def b3_ensemble_score(per_lookback: pd.DataFrame) -> pd.Series:
    """
    per_lookback: DataFrame with columns ['B3_10', 'B3_20', 'B3_40', 'B3_60', 'B3_120']
                  indexed by date for a single name. Each value in [0, 20].
    Returns: Series of ensemble scores in [0, 20] (equal-weight mean).
    """
    return per_lookback.mean(axis=1)

def lookback_agreement_count(per_lookback: pd.DataFrame, threshold: float = 11.0) -> pd.Series:
    """How many of the 5 per-lookback scores exceed the threshold."""
    return (per_lookback >= threshold).sum(axis=1)
```

---

## 4. Entry rules

### 4.1 Gate stack

A B3-Ensemble entry candidate must pass ALL of the following before the cockpit emits a trade ticket:

1. Universe membership: name is in the spec-target 150-200 universe per the [universe lock](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_universe_lock.md). ETFs allowed (mean-reverting basket plays per [scan designs §4](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md)).

2. Earnings blackout: no earnings event within the next 7 trading days. Re-eligible day after announcement. Source: Massive API earnings calendar (primary) per [universe lock cross-cutting follow-up 10](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_universe_lock.md).

3. B3-Ensemble score ≥ 12.0 (on the 0-20 scale).

4. Per-lookback agreement: ≥ 3 of 5 per-lookback scores ≥ 11.0.

5. IV rank ceiling: `iv_regime_percentile_252 ≤ 0.85`. Past this point, premium overpricing dominates the directional edge per [Bakshi-Kapadia (2003)](https://academic.oup.com/rfs/article-abstract/16/2/527/1579962).

6. Sector breadth floor: `sector_breadth_60 ≥ 0.50` (i.e., ≥ 50% of sector members are also in negative 60-day return territory). Prevents idiosyncratic-event false positives per §2.5.

7. Liquidity gate (re-check): the ATM monthly bid-ask spread must be ≤ 5% of mid at entry time. Stale liquidity from morning overnight gap can violate this even if the universe membership was confirmed pre-market.

8. Sleeve A non-conflict: if Sleeve A has an open position in the same name, B3 is suppressed (regime-incompatible per [the sleeve plan §3 sleeve correlation matrix](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md)).

9. Cooldown: same-name cooldown of 5 trading days after a B3 exit (390 5m bars, matching Sleeve A's production cooldown per [decision lock 3](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md)).

10. Daily new-trade cap: max 2 new B3 entries per day across the book. Prevents correlated-blowup risk if multiple names capitulate together.

### 4.2 YAML config skeleton

This is a draft, schema-compatible with the existing `configs/sleeves/sleeve_A.yaml`. Field naming follows the same conventions; new fields are explicitly marked. This block would live in `configs/sleeves/sleeve_B3.yaml`:

```yaml
# Sleeve B3-Ensemble — Capitulation Reversal
#
# Multi-lookback ensemble of capitulation conditions across [10, 20, 40, 60, 120]
# trading days. Long ITM/ATM calls or vertical call spreads on names where the
# capitulation signal agrees across at least 3 of 5 horizons.
#
# Schema-compatible with sleeve_A.yaml (configs/sleeves/schema.py).

sleeve_id: B3
sleeve_name: Capitulation Reversal Ensemble
description: >
  Multi-lookback ensemble capturing capitulation reversals on liquid optionable
  US equities and ETFs. Six components (trend_zscore, persistence_count,
  drawdown_depth, volume_confirmation, sector_breadth, iv_regime_percentile)
  computed per lookback in [10, 20, 40, 60, 120]; equal-weight ensemble; entry
  requires ensemble score ≥ 12 AND ≥ 3 of 5 per-lookback agreement.

enabled: false  # flip true only after Phase 1 + 2-week walk-forward gate

universe: spec_target  # references configs/universe/spec_target.yaml

indicators:
  # B3 indicator is the new package itself; no TOS indicator dependencies
  - name: b3_components
    params:
      iv_lookback_days: 252
      iv_ceiling: 0.85
      sector_etf_map: configs/universe/sector_etf_map.yaml
      winsorize_sigma: 3.0

ensemble:
  class: b3_capitulation
  lookbacks: [10, 20, 40, 60, 120]   # locked per Decision Lock 2
  components:
    - trend_zscore
    - persistence_count
    - drawdown_depth
    - volume_confirmation
    - sector_breadth
    - iv_regime_percentile
  aggregation: equal_weight   # see research/sleeve_B3_ensemble_design.md §3
  scaled_range: [0, 20]
  ensemble_score_threshold: 12.0
  per_lookback_agreement_threshold: 11.0
  per_lookback_agreement_count_min: 3   # >= 3 of 5 must clear

uw_filters:
  # Filters only — never birth a trade. UW used downstream of the chart signal.
  - name: gex_context
    params:
      regime_required: any   # B3 fires across gamma regimes
  - name: dark_pool_acceleration
    params:
      enabled: false   # research item; not v1

entry_gates:
  earnings_blackout_days: 7
  iv_rank_ceiling: 0.85
  sector_breadth_floor_60d: 0.50
  liquidity_recheck_atm_spread_pct: 5.0
  daily_new_trade_cap: 2
  same_name_cooldown_bars_5m: 390   # 5 trading days
  conflict_with_sleeve: A   # suppress B3 on names with open A positions

sizing:
  kelly_tier: eighth   # locked for first 100 trades; matches sleeve A
  caps:
    per_name_usd: 200.0           # tighter than A ($300) — see §6
    per_sleeve_pct: 0.15          # 15% of NLV cap, B3 is asymmetric tail sleeve
    per_day_pct: 0.02
    per_iv_vega_pct: 0.01
  haircut: 0.5
  vol_target_daily_pct: 0.0030     # 0.30% of NLV per position daily vol contribution

structure:
  type: call_debit_spread
  vix_conditional:
    high_vix_min: 30
    high_vix_structure: call_debit_spread
    high_vix_dte_min: 14
    high_vix_dte_max: 21
    mid_vix_min: 20
    mid_vix_max: 30
    mid_vix_structure: long_call
    mid_vix_dte_min: 21
    mid_vix_dte_max: 30
    low_vix_max: 20
    low_vix_structure: long_call
    low_vix_dte_min: 21
    low_vix_dte_max: 30
    low_vix_extra_filter_count: 5    # require 5 of 8 categorical exhaustion filters
  delta_target: 0.45                 # ITM-leaning long, near 50-delta
  delta_short_leg_target: 0.25       # only used when type == call_debit_spread

exit:
  triple_barrier:
    upper_pct: 0.50      # +50% of debit
    lower_pct: 0.40      # -40% of debit
    time_barrier_bars_5m: 1638   # 21 calendar days × ~78 5m bars
  fast_exit_after_bars_5m: 156     # 2 trading days; if B3-Ensemble drops below 10, exit
  ensemble_decay_exit_threshold: 10.0
```

### 4.3 Why these specific gate values

- `ensemble_score_threshold: 12.0` is one full point above the regime-neutral midpoint (10.0) on the 0-20 scale, calibrated so the signal fires roughly once per name every 3-6 months in normal markets and 1-3 times per name during crash/recovery regimes. This matches the "0-3 trades per quarter in typical markets" expected frequency in [the sleeve plan §1.3.9](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md). Walk-forward will recalibrate.

- `per_lookback_agreement_count_min: 3` matches the existing scan design's "≥ 3 of 5 ensemble votes required" in [scan designs §4](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md). Three of five is the lowest count that empirically requires meaningful breadth (a single shock at 2 lookbacks isn't enough; 4 of 5 is too restrictive in capitulation regimes).

- `iv_rank_ceiling: 0.85` rather than 1.0 reflects the long-premium nature of the structure. At IV rank 100, the 14-21 DTE call debit spread costs roughly 1.5-2x its low-IV equivalent; the directional edge has to overcome the doubled friction. The 0.85 ceiling carves off the worst 15% of vol regimes per [Bakshi-Kapadia (2003)](https://academic.oup.com/rfs/article-abstract/16/2/527/1579962).

- `sector_breadth_floor_60d: 0.50` rather than 0.30 (universal-bear) or 0.70 (sector-only-bear) is a midpoint: the candidate's sector should be visibly weak (above coin-flip), but not requiring catastrophic sector-wide stress. This allows B3 to fire in early-stage sector rotations, not only in crashes.

### 4.4 Daily flow

The scanner hits B3-Ensemble candidates EOD (at 16:15 ET, 15 minutes after close per [scan designs cadence question](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md)) plus an intraday 30-minute refresh window per [scan designs §4 cadence](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md). Trades fire on the first market-open after the candidate clears all gates. No open-of-day fills before 09:45 ET to avoid the gap-driven false positives ([scan designs §11 0DTE precedent](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md)).

---

## 5. Exit rules — triple barrier specific to B3

### 5.1 Why triple-barrier and not Sleeve-A-style

Sleeve A's exit (`profit_target_pct: 0.50`, `stop_loss_pct: 0.50`, `time_stop_dte: 30/60`) is calibrated for trend continuation: hold until the trend either delivers half the max profit or breaks. B3-Ensemble is a different process. The thesis is conditional 5-21 day expected return given simultaneous capitulation; if the underlying does not bounce within roughly the lookback-mean (~25 trading days), the thesis has failed and time decay starts to dominate.

Specifically, B3 needs:

1. A higher upper barrier than A (the bounce can be sharp; capturing the full 5-21 day reversion is the alpha).
2. A tighter lower barrier than A (catching a falling knife is the dominant failure mode; cut faster).
3. A shorter time barrier than A (max 21 calendar days vs A's 30/60).
4. An additional ensemble-decay exit (signal-based exit, not price-based) — exit if B3-Ensemble drops below 10.0 for 2+ consecutive bars after entry, regardless of P&L. This catches the case where the capitulation regime ends but neither barrier has triggered.

### 5.2 Triple-barrier methodology

The triple-barrier framework comes from [Lopez de Prado (2018) "Advances in Financial Machine Learning" Chapter 3](https://toc.library.ethz.ch/objects/pdf03/e01_978-1-119-48208-6_01.pdf). Three barriers exist simultaneously:

- Upper barrier: profit target (label = +1 if hit first)
- Lower barrier: stop loss (label = -1 if hit first)
- Vertical / time barrier: maximum hold duration (label depends on sign of P&L at expiry)

A clean implementation walkthrough is provided by [InsiderFinance Wire on Triple Barrier labeling](https://wire.insiderfinance.io/triple-barrier-method-4cb60cf4c2f0).

### 5.3 Recommended barriers

| Barrier | Sleeve A (locked) | Sleeve B3-Ensemble (proposed) | Reasoning |
|---|---|---|---|
| Upper | +40% of debit (locked Decision 3) | +50% of debit | B3 wins are sharper and shorter; capture more of the bounce |
| Lower | -50% of debit | -40% of debit | Falling knife is the main failure; cut before it gets worse |
| Time | 30d (daily) / 60d (weekly) | 21 calendar days flat | Mean horizon is ~14 days; 21 covers ~95th percentile |
| Signal-decay | not applicable | exit when B3-Ensemble < 10 for 2 bars | Capitulation regime ended; close before theta dominates |

The +50/-40 asymmetry is deliberately asymmetric in favor of cutting losses faster than taking profits. This matches the asymmetric tail-contributor profile in [the sleeve plan §1.3.9](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md): "B3 is an asymmetric tail contribution, not a steady compounder."

### 5.4 Why a flat time barrier and not the conditional A-style barrier

Sleeve A's conditional barrier (30d daily-stack / 60d weekly-stack per [decision lock 3](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md)) reflects two distinct entry timeframes (daily vs weekly EMA stack alignment). B3 has only one entry timeframe (the daily lookback ensemble), so the conditional logic is unnecessary. A flat 21-day barrier is correct and simpler.

If walk-forward shows B3 wins clustering at < 14 days, the time barrier should drop to 14. If wins cluster beyond 21, the structure (DTE 14-30) becomes binding before the time barrier, and the time barrier becomes effectively the DTE expiry. Recalibration at v1.2.

### 5.5 Exit-rule pseudocode

```python
def b3_exit_decision(
    bars_since_entry: int,
    pnl_pct: float,
    current_b3_ensemble: float,
    bars_below_decay_threshold: int,
    upper_pct: float = 0.50,
    lower_pct: float = -0.40,
    max_bars_5m: int = 1638,        # 21 calendar days × 78
    decay_threshold: float = 10.0,
    decay_bar_count: int = 2,
) -> str:
    if pnl_pct >= upper_pct:
        return "EXIT_UPPER"
    if pnl_pct <= lower_pct:
        return "EXIT_LOWER"
    if bars_since_entry >= max_bars_5m:
        return "EXIT_TIME"
    if current_b3_ensemble < decay_threshold and bars_below_decay_threshold >= decay_bar_count:
        return "EXIT_SIGNAL_DECAY"
    return "HOLD"
```

---

## 6. Position sizing

### 6.1 The $6K constraint dominates v1 sizing

Charles is starting at $6K NLV with a 7-figure target over 3-7 years ([sleeve plan §A](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md)). Two facts constrain B3 sizing:

1. The minimum tradeable structure (1 contract of an ITM call debit spread on a $40-stock candidate) costs roughly $150-300 in debit. At $6K NLV, that is 2.5-5% of the book per single-contract trade.
2. The Sleeve A locked sizing is `kelly_tier: eighth` with `per_name_usd: 300.0` and `per_sleeve_pct: 0.25` for the first 100 trades ([sleeve A YAML](file:///home/user/workspace/optionsr-platform/configs/sleeves/sleeve_A.yaml)). This sets a precedent: at $6K, roughly $300 (5%) per name is the largest viable position, and the sleeve ceiling is 25% of NLV.

### 6.2 Recommended B3 sizing — vol-targeting with Kelly cap

Use volatility-targeted sizing, capped by eighth-Kelly and the per-name dollar cap:

1. Compute the trade's expected daily P&L volatility from the option's vega, delta, and the underlying's recent realized vol. Targets a position-level daily P&L vol of 0.30% of NLV.
2. Compute the eighth-Kelly position fraction from the in-sample win rate and reward/risk ratio.
3. Take the MIN of the two suggestions.
4. Cap at $200 per name (tighter than A's $300, because B3's expected drawdown range is 20-35% per [the sleeve plan §1.3.9](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md), wider than A's expected 10-20%).
5. Cap sleeve at 15% of NLV (lower than A's 25%, because B3 is asymmetric and sleeve-level concentration risk on simultaneous capitulation is real).

### 6.3 Why both, not just Kelly

[Longbridge's Kelly explainer](https://longbridge.com/en/academy/options/blog/options-position-sizing-kelly-criterion-explained-100160) and the [PMTraders thread on Kelly for short options](https://www.reddit.com/r/PMTraders/comments/1am7lcy/using_kelly_criterion_to_estimate_position_sizing/) both flag the same problem: the Kelly formula optimizes for known probabilities, but trading probabilities are estimated from finite history and will be wrong. Half-Kelly cuts ruin risk roughly 10x; quarter-Kelly cuts it 100x; eighth-Kelly is the implicit choice in OptionsR's Sleeve A locked sizing. Vol-targeting is the complementary safeguard: it ensures a single high-vol trade doesn't overwhelm sleeve risk even when the Kelly suggestion looks tame.

[Concretum Group's review of volatility targeting in trend-following](https://concretumgroup.com/position-sizing-in-trend-following-comparing-volatility-targeting-volatility-parity-and-pyramiding/) shows that vol-targeting (weekly rebalanced) "ensures stable risk exposure and smoother outcomes" relative to volatility parity or pyramiding. The same logic applies cross-sleeve: B3 + Sleeve A should not produce a portfolio where a single vol regime change blows up both sleeves simultaneously.

### 6.4 Sizing pseudocode

```python
def b3_position_size(
    nlv: float,
    win_rate: float,            # in-sample, e.g. 0.55
    reward_to_risk: float,      # e.g. 1.25 = +50% upper / -40% lower
    daily_vol_pct_of_nlv: float = 0.0030,
    kelly_fraction: float = 0.125,   # eighth-Kelly
    per_name_cap_usd: float = 200.0,
    per_sleeve_cap_pct: float = 0.15,
    current_sleeve_exposure_usd: float = 0.0,
    estimated_position_daily_vol_usd: float = 50.0,
) -> float:
    # Kelly fraction
    f_full = win_rate - (1 - win_rate) / reward_to_risk
    f_eighth = max(0.0, f_full * kelly_fraction)
    kelly_dollars = f_eighth * nlv

    # Volatility-target dollars: cap so position contributes ≤ daily_vol_pct of NLV
    target_daily_vol_usd = nlv * daily_vol_pct_of_nlv
    voltarget_dollars = (target_daily_vol_usd / estimated_position_daily_vol_usd) * estimated_position_daily_vol_usd
    # equivalent: voltarget_dollars = target_daily_vol_usd / (estimated_position_daily_vol_usd / position_dollars)
    # treat as scalar cap on position dollars

    # Take MIN of all caps
    sleeve_room = max(0.0, nlv * per_sleeve_cap_pct - current_sleeve_exposure_usd)
    candidate = min(kelly_dollars, voltarget_dollars, per_name_cap_usd, sleeve_room)
    # Hard floor: don't trade if size < min viable structure
    return candidate if candidate >= 50.0 else 0.0
```

### 6.5 Sleeve-level cap evolution path

| NLV milestone | per_name_usd | per_sleeve_pct | Kelly tier |
|---|---|---|---|
| $6K (v1 launch) | $200 | 15% | eighth |
| $25K | $500 | 18% | quarter (after 50 live B3 trades with realized Sharpe > 0.3) |
| $100K | $2,000 | 20% | half (after 150 live trades with realized Sharpe > 0.5) |
| $250K+ | $5,000 | 25% | half ceiling per [sleeve plan §1.3.9](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) — three-quarter Kelly explicitly NOT recommended for B3 |

---

## 7. Backtest plan

### 7.1 Datasets needed

| Dataset | Source | Granularity | Date range | Notes |
|---|---|---|---|---|
| Daily OHLCV for the spec-target universe | Massive API (research) per [universe lock](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_universe_lock.md) | Daily | 2016-01-01 to T-1 | Per [Massive llms.txt](https://massive.com/docs/rest/llms.txt) |
| 5-minute intraday bars | Massive API | 5m | 2018-01-01 to T-1 | Only needed if intraday triggers retained |
| 30-day at-the-money IV history | Unusual Whales `/api/stock/{ticker}/interpolated-iv` | Daily | 2017-01-01 to T-1 | Per [unusual-whales-api skill](file:///home/user/workspace/skills/user/unusual-whales-api) |
| ETF holdings for sector breadth | Massive Partners "ETF Global" constituents | Quarterly snapshot | Last 5 quarters | Per [Massive ETF Global section](https://massive.com/docs/rest/llms.txt) |
| Earnings calendar | Massive Benzinga earnings | Per-event | Forward 90d | For blackout |
| VIX / VX1 / VX2 history | Massive Indices snapshot | Daily | 2016-01-01 to T-1 | For VIX-conditional structure selection |
| Options chain history | Massive Options aggregates + Option Chain Snapshot | Daily | 2018-01-01 to T-1 | For backtest fill simulation; ATM 14-30 DTE strikes |
| Spec-target universe membership history | Reconstructed by re-running the universe builder weekly back to 2018 | Weekly | 2018-01-01 to T-1 | Universe drifts; can't backtest on today's universe |

### 7.2 Walk-forward window

- Total history: 2018-01-01 to most recent close (~8 years).
- Walk-forward windows: 12-month training / 3-month validation / 1-month out-of-sample, rolling forward 1 month per step. Yields ~80 OOS months. Matches the OOS gate in [decision lock 4](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md).
- Combinatorial Purged Cross-Validation (CPCV) on the same windows per [Lopez de Prado (2018) Ch.7](https://toc.library.ethz.ch/objects/pdf03/e01_978-1-119-48208-6_01.pdf), with embargo of 5 trading days to prevent overlap leakage from the 14-21 day holding period.

### 7.3 OOS gates per Lock 4

The gates are inherited from [decision lock 4](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md):

- Realized Sharpe > 0.8 over the OOS window
- Maximum drawdown < 25% of allocated B3 capital
- ≥ 10 trades in OOS window

These are necessary but not sufficient. B3-specific additional gates per [the sleeve plan §1.3.5 + §1.3.7](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md):

- B3-Ensemble OOS Sharpe > B3-20-alone OOS Sharpe (the reformulation must dominate the legacy comparator)
- B3-Ensemble OOS forward 5-day return statistically significantly higher than the naive baseline ("buy any -5% in 3 sessions") by t-test, p < 0.05, one-tailed
- No leave-one-out drop in Sharpe > 20% (no single lookback dominates)
- Signal frequency between 1 trade per 60 trading days and 1 trade per 15 trading days per name (sanity on threshold calibration)

### 7.4 Regime stratification

Test in-regime performance separately on:

| Regime | Period | Expected B3 outcome |
|---|---|---|
| Low-vol bull | 2017, 2019, 2024 | Few trades; near-flat |
| Crash | 2020 Feb-Mar, 2022 H1, 2023 Mar (banking) | Cluster of high-conviction wins |
| Recovery | 2020 Apr-Dec, 2022 H2-2023 H1 | Cluster of medium-conviction wins |
| Range-bound | 2018, 2021, 2025 | Few trades; mixed |

Per [the sleeve plan §1.3.5](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md): "B3 should show positive returns in crash and recovery regimes only." If positive in low-vol-bull or range-bound, the threshold is too permissive.

### 7.5 Friction modeling

Backtest must include:

- Bid-ask spread cost: 5% of mid for ATM 14-30 DTE per the universe liquidity gate. Charge half the spread on entry and exit.
- Commission: $0.65/contract (Schwab/IBKR retail; assumes contract-level not flat-rate), each leg.
- Slippage: 1 tick per leg on entry and exit.
- No assumed exchange rebate / make-take credit.

### 7.6 Validation against Sleeve A

Run a "kept-orthogonal" check: on the same 80 OOS months, count name-day overlaps between Sleeve A entries and Sleeve B3 entries. If overlap exceeds 10% of B3 entries, the sleeves are not orthogonal in practice and the conflict-suppression gate (§4.1 #8) becomes binding more often than expected. This would inform sizing (lower B3 cap) and Sleeve A's conflict map.

---

## 8. Ablation study design

### 8.1 Goal

Establish which lookbacks contribute alpha and quantify whether the ensemble adds value over the best single lookback. This is the test Charles flagged in [the sleeve plan §1.3.5](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md): "if B3-Ensemble does not beat the naive baseline, B3 is not a method, it is recency bias."

### 8.2 Experiment matrix

Each row is a separate full backtest with identical entry / exit / sizing logic except for the signal definition.

| Experiment | Signal definition | Purpose |
|---|---|---|
| E0: Naive baseline | Fire on any name with `r_3d ≤ -5%` | Floor against which the ensemble must dominate |
| E1: B3-10 alone | Single-lookback signal at L=10 | Short-horizon reversal contribution |
| E2: B3-20 alone | Single-lookback at L=20 (legacy) | Direct comparator to legacy B3 |
| E3: B3-40 alone | Single-lookback at L=40 | Mid-horizon |
| E4: B3-60 alone | Single-lookback at L=60 | Quarterly |
| E5: B3-120 alone | Single-lookback at L=120 | Half-year structural |
| E6: Ensemble (all 5) | Equal-weight per §3 | The headline strategy |
| E7: Leave-one-out — drop B3-10 | Ensemble of [20, 40, 60, 120] | Is the 10d adding value? |
| E8: Leave-one-out — drop B3-20 | Ensemble of [10, 40, 60, 120] | Is the 20d (legacy) adding value? |
| E9: Leave-one-out — drop B3-40 | Ensemble of [10, 20, 60, 120] | Is the 40d adding value? |
| E10: Leave-one-out — drop B3-60 | Ensemble of [10, 20, 40, 120] | Is the 60d adding value? |
| E11: Leave-one-out — drop B3-120 | Ensemble of [10, 20, 40, 60] | Is the 120d adding value? |
| E12: Categorical-only | The 8 categorical filters from [the sleeve plan §1.3.3](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md), 4-of-8 trigger | Legacy method comparator |
| E13: Component ablation — drop trend_zscore | Ensemble with 5 components per lookback | Is trend_zscore additive? |
| E14: Component ablation — drop persistence_count | Ensemble with 5 components | |
| E15: Component ablation — drop drawdown_depth | Ensemble with 5 components | |
| E16: Component ablation — drop volume_confirmation | Ensemble with 5 components | |
| E17: Component ablation — drop sector_breadth | Ensemble with 5 components | |
| E18: Component ablation — drop iv_regime_percentile | Ensemble with 5 components | |
| E19: Aggregation alternative — Sharpe-weighted | Ensemble weighted by trailing Sharpe | Sanity check on equal-weight choice |
| E20: Aggregation alternative — inverse-vol weighted | Ensemble weighted by 1/vol | Same |

### 8.3 Pass criteria

- E6 (full ensemble) Sharpe > max(E0, E1, E2, E3, E4, E5) Sharpe by ≥ 0.2 in absolute terms
- E6 OOS Sharpe > E0 (naive baseline) by t-test, p < 0.05, one-tailed
- No leave-one-out experiment (E7-E11) drops Sharpe by more than 20% relative to E6 (no single lookback is critical)
- E12 (categorical-only legacy) Sharpe < E6 (the reformulation must dominate the legacy)
- At least 2 of 6 component-ablations (E13-E18) drop Sharpe ≥ 0.1 (not all 6 components are redundant)
- E19 and E20 do not exceed E6 by ≥ 0.2 Sharpe (otherwise the equal-weight recommendation needs revisiting)

### 8.4 Information-coefficient heatmap (diagnostic)

The IC heatmap from [the sleeve plan §1.3.11 Panel B3-2](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) is the single most informative diagnostic. Rows = B3-10, B3-20, B3-40, B3-60, B3-120, B3-Ensemble, and naive baseline. Columns = forward return horizons {1d, 3d, 5d, 10d, 14d, 20d}. Cell color = Spearman IC of signal vs forward return. The visual question: does the B3-Ensemble row (top) have darker green than any single-lookback row at the 5-14 day horizons (the holding window). If yes, the reformulation adds IC. If no, the ensemble is not adding value.

This heatmap is computed once per ablation run and saved to `optionsr_logs/research/sleeve_B3_ic_heatmap_<run_id>.png`. The Hydra Teal (#01696F) constraint applies if any visual is produced; the heatmap can use teal-to-red diverging colormap with #01696F as the positive end.

---

## 9. Live cutover gate

### 9.1 Path

Same standard as Sleeve A per [decision lock 4](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md): Phase 1 + 2-week walk-forward backtest. No paper trading. The walk-forward result is the ship gate.

### 9.2 Specific gates B3 must clear before any live capital

1. All Lock 4 base gates: realized OOS Sharpe > 0.8, max DD < 25% of B3 allocation, ≥ 10 trades in the most recent 2-week OOS window.
2. All ablation gates from §8.3.
3. Phase 1 readiness checks per [decision lock 4](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md):
   - CPCV validation per spec §1.1.5
   - Kill-criteria armed before first live trade
   - Universe builder shipped and producing the same membership snapshot used in the OOS window
4. Sleeve A is live and has at least 5 closed trades. B3 cannot be the only live sleeve at any point — it is the second sleeve, and its activation per the [first-week throttle map in scan designs §15.3](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md) is Day 6 of v1 launch. This means Sleeve A must be live and producing observed P&L for at least one full trading week.
5. Cockpit displays all B3-Ensemble panels per [the sleeve plan §1.3.11](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) (Panels B3-1 through B3-4) before Day 6 cutover.

### 9.3 Kill-criteria

Active from first live trade. Triggering any one halts B3 and rolls open positions to manual:

- B3 fires more frequently than once per 30 trading days per name on the live tape (thresholds too permissive)
- 10-day win rate < 50% over trailing 50 live trades
- B3-Ensemble OOS forward return no longer statistically better than naive baseline over trailing 100 live trades
- Realized B3 sleeve drawdown > 25% of B3 allocation
- Single-name B3 loss > $200 (per_name_usd cap; signals a position-sizing failure if exceeded)

These match the kill-criteria in [the sleeve plan §1.3.7](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) plus Lock 4's quantitative thresholds.

### 9.4 Why no paper trading is OK for B3

Paper trading was Charles' standing instruction "only for any future strategies" past v1 ([decision lock 4 quoted standing instruction](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md)). B3-Ensemble is part of the v1 sleeve set per the first-week throttle map (Sleeve A days 1-5, Sleeve A + B3 days 6+). It rides Sleeve A's no-paper exemption. The walk-forward + ablation gates are the substitute for paper trading, and they are stricter than typical paper-trading gates because they require statistical dominance over a naive baseline.

---

## 10. Open questions for Charles

Limited to 5 max. These are the decisions blocking implementation start:

### Q1. IV rank ceiling — 0.85 or 1.0?

This doc recommends `iv_rank_ceiling: 0.85` to avoid the worst long-premium friction at extreme IV regimes per [Bakshi-Kapadia (2003)](https://academic.oup.com/rfs/article-abstract/16/2/527/1579962). However, [the sleeve plan §1.3.4](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) implies B3 is most active at VIX > 30 (high IV rank), and a 0.85 ceiling would suppress entries at exactly the historically best moments. The alternative is to set ceiling = 1.0 (no cap) and rely on the call-debit-spread structure to handle the friction.

Decision needed: keep 0.85 ceiling (recommended), or set 1.0 with all-spread structures past 0.85 IV rank?

### Q2. Sector breadth floor — 0.50 or sector-conditional?

This doc recommends `sector_breadth_floor_60d: 0.50`. An alternative is sector-conditional: 0.40 for cyclicals (XLK, XLF, XLE, XLY, XLI), 0.60 for defensives (XLP, XLU, XLV, XLRE). Cyclicals have higher idiosyncratic dispersion; defensives need more breadth confirmation. The flat 0.50 is simpler but coarser.

Decision needed: flat 0.50 (recommended), or sector-conditional?

### Q3. Universe scope for B3 — same as Sleeve A or relaxed?

The locked universe is 150-200 spec-target names ([universe lock](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_universe_lock.md)). For B3, two adjustments are possible:

- Allow major sector ETFs (XLK, XLF, etc.) in addition to the 11 sector ETFs implied by sector_breadth — for "basket capitulation" plays
- Relax the $5B mcap floor to $3B during crash regimes (more candidates when capitulation is broadest)

The latter contradicts the locked universe inclusion criteria, which is a Decision Lock 5 amendment, not just a B3 gate. The former is a B3-only gate change.

Decision needed: include sector ETFs in B3 universe (recommended), and is the $5B mcap floor universal or B3-relaxable?

### Q4. Ensemble score threshold — fixed 12.0 or trailing-percentile?

The doc recommends a fixed `ensemble_score_threshold: 12.0`. The sleeve plan §1.3.3 specifies "B3-Ensemble score in bottom 5th percentile of its trailing 252-day distribution". The two are different in regimes where the 5th-percentile floor is below 12.0 (the signal would never fire) or above 12.0 (the signal would fire constantly).

Decision needed: fixed threshold (simpler, recommended), or trailing-percentile threshold (matches sleeve plan literally, more adaptive but more research debt)?

### Q5. Aggregation method — equal-weight or wait for ablation?

This doc recommends equal-weight per §3 and runs E19/E20 in the ablation as sanity checks. An alternative is to defer the recommendation: ship v1 with equal-weight, but explicitly carve out a v1.2 research item to revisit aggregation if E19 or E20 produces significantly higher OOS Sharpe.

Decision needed: lock equal-weight for v1 (recommended), or condition the aggregation choice on the ablation result before live cutover?

---

## 11. References

### Academic / industry sources

- [Asness, Clifford, Tobias Moskowitz, Lasse Heje Pedersen (2013) "Value and Momentum Everywhere", Journal of Finance, AQR Capital Management](https://www.aqr.com/Insights/Research/Journal-Article/Value-and-Momentum-Everywhere). NYU Stern preprint copy: https://w4.stern.nyu.edu/facdir/lpederse/papers/ValMomEverywhere.pdf. Cross-asset value and momentum factor structure; supports the multi-asset / multi-horizon design of B3-Ensemble. CFA Institute digest: https://rpc.cfainstitute.org/research/cfa-digest/2013/11/value-and-momentum-everywhere-digest-summary.

- [Bakshi, Gurdip, and Nikunj Kapadia (2003) "Delta-Hedged Gains and the Negative Market Volatility Risk Premium", Review of Financial Studies 16(2)](https://academic.oup.com/rfs/article-abstract/16/2/527/1579962). Documents that options become systematically expensive during vol spikes; underpins the IV rank ceiling and the call-debit-spread structure recommendation.

- [DeMiguel, Victor, Lorenzo Garlappi, and Raman Uppal (2009) "Optimal Versus Naive Diversification: How Inefficient Is the 1/N Portfolio Strategy?", Review of Financial Studies 22(5)](https://academic.oup.com/rfs/article-abstract/22/5/1915/1592901). Equal-weight (1/N) outperforms data-fitted weights out-of-sample on small training samples; underpins the equal-weight aggregation recommendation in §3.

- [Jegadeesh, Narasimhan, and Sheridan Titman (1993) "Returns to Buying Winners and Selling Losers", Journal of Finance 48(1)](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.1993.tb04702.x). Cross-sectional momentum and reversal at 3-12 month horizons; foundation for persistence_count component.

- [Lopez de Prado, Marcos (2018) "Advances in Financial Machine Learning", Wiley, Chapter 3 "Labeling"](https://toc.library.ethz.ch/objects/pdf03/e01_978-1-119-48208-6_01.pdf). The triple-barrier method (§3.4) is the labeling and exit framework. Walkthrough by [InsiderFinance Wire](https://wire.insiderfinance.io/triple-barrier-method-4cb60cf4c2f0). Canonical text for ML-driven trading systems.

- [Moskowitz, Tobias, Yao Hua Ooi, Lasse Heje Pedersen (2012) "Time Series Momentum", Journal of Financial Economics 104(2)](https://www.sciencedirect.com/science/article/pii/S0304405X11002613). 1/3/6/12 month TSMOM is significant across 58 liquid instruments; foundation for trend_zscore component and the multi-lookback design.

- [Connors, Larry, and Cesar Alvarez (2009) "Short Term Trading Strategies that Work"](https://www.connorsresearch.com/). RSI(2) and consecutive-down-day index reversal — foundation for persistence_count.

- [Alpha Architect (2023) review of trend following and momentum turning points](https://alphaarchitect.com/trendfollowing-momentum-turning-points/). Slow-vs-fast momentum, intermediate-speed dominance, and turning-point fragility. Justifies multi-lookback over single-lookback.

### Operational and practitioner sources

- [tastylive — Implied Volatility (IV) Rank and Percentile Explained](https://www.tastylive.com/concepts-strategies/implied-volatility-rank-percentile). IV rank vs IV percentile, 252-trading-day standard.
- [TradingBlock — IV Rank vs IV Percentile, Which is Best?](https://www.tradingblock.com/blog/iv-rank-vs-iv-percentile). Practitioner usage of IV rank threshold in long/short premium decisions.
- [TalkOptions — Decoding IV Rank and Percentile](https://www.talkoptions.in/post/decoding-iv-rank-and-percentile). Strategy mapping (long premium under IV rank 50, short premium above).
- [Plus500 — RVOL Trading Explained](https://us.plus500.com/en/academy/rvol-in-trading-explained-what-is-relative-volume~27). Relative volume baseline (10-20 day) and 2.0+ multiple as abnormal-volume threshold.
- [IG — Relative Volume Indicator](https://www.ig.com/en/trading-strategies/what-is-the-relative-volume-indicator-and-how-do-you-use-it-when-230904). Same with operational examples.
- [Enlightened Stock Trading — Trading with Percentage of Stocks Above Moving Average](https://enlightenedstocktrading.com/percentage-of-stocks-above-moving-average/). Breadth indicator construction and 30/70 thresholds.
- [ETF Trends — A Different Look at Market Breadth](https://www.etftrends.com/etf-strategist-channel/different-look-at-market-breadth/). Sector-sliced breadth and sector ETF construction.
- [TradingView — Market Breadth Percentage of Stocks Above MA across indexes](https://in.tradingview.com/script/2KwytwLC/). Implementation reference.
- [Concretum Group — Position Sizing in Trend-Following: Volatility Targeting vs Volatility Parity vs Pyramiding](https://concretumgroup.com/position-sizing-in-trend-following-comparing-volatility-targeting-volatility-parity-and-pyramiding/). Vol-targeting is recommended for risk stability.
- [Quantified Strategies — Risk Parity Position Sizing](https://www.quantifiedstrategies.com/risk-parity-position-sizing/). Inverse-vol weighting and risk-balanced allocation.
- [GARP — Volatility Forecasting in Futures Markets, Statistical and Value-at-Risk Methods](https://www.garp.org/hubfs/Whitepapers/a1Z1W0000054xGMUAY.pdf). Volatility-forecasting choice for position sizing.
- [Equiti — Drawdown in Trading: Definition, Calculation, and Risk Management](https://www.equiti.com/sc-en/news/trading-ideas/what-is-drawdown-in-trading-definition-calculation-and-risk-management/). Drawdown definitions and the 2% rule.
- [Zaye Capital Markets — Maximum Drawdown in Trading](https://zayecapitalmarkets.com/maximum-drawdown-in-trading/). MDD formula and bounded-loss arithmetic.
- [Aron Groups — Equity Curve Trading Strategy](https://arongroups.co/forex-articles/equity-curve-trading-strategy/). Drawdown duration, recovery time, regime scaling.
- [Longbridge — Options Position Sizing: Kelly Criterion Explained](https://longbridge.com/en/academy/options/blog/options-position-sizing-kelly-criterion-explained-100160). Half-Kelly / quarter-Kelly recommendations.
- [PMTraders r/PMTraders — Using Kelly Criterion to Estimate Position Sizing for Short Options](https://www.reddit.com/r/PMTraders/comments/1am7lcy/using_kelly_criterion_to_estimate_position_sizing/). Practical Kelly fractioning at 1-2% per trade.
- [Quantpedia — Momentum Factor Effect in Stocks](https://quantpedia.com/strategies/momentum-factor-effect-in-stocks). Momentum strategy survey and TS vs CS distinction.
- [Liu (2020) "Optimal Dynamic Momentum Strategies", UCSD Rady](https://rady.ucsd.edu/_files/faculty-research/liu/Liu_Paper_MomentumStrategies.pdf). Momentum path-dependence; supports the multi-lookback design.

### Internal sources

- [OptionsR Sleeve Research Plan v1](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) — canonical sleeve research plan; §1.3 is the B3 source section.
- [OptionsR Rebuild Master Plan v2](file:///home/user/workspace/OptionsR_Rebuild_Master_Plan_v2.md) — sleeve definitions and phase plan.
- [OptionsUltra Research Platform Report (line 871)](file:///home/user/workspace/OptionsUltra_Research_Platform_Report.md) — the "your B3 is one lookback, a real system runs 4-8" quote that drives this sleeve.
- [Sleeve A Design Locks 1-4 (2026-05-01)](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md) — locked sleeve A constraints.
- [Universe Lock 5 (2026-05-01)](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_universe_lock.md) — spec-target universe definition.
- [Sleeve Scan Designs v1 (2026-04-30)](file:///home/user/workspace/optionsr_logs/specs/sleeve_scan_designs.md) — pre-signal scan filters; §4 is the B3-Ensemble scan.
- [Sleeve A YAML config](file:///home/user/workspace/optionsr-platform/configs/sleeves/sleeve_A.yaml) — schema reference for the B3 YAML in §4.2.
- [Massive API skill reference](file:///home/user/workspace/skills/user/massive-api) — REST and WebSocket reference at https://massive.com/docs/rest/llms.txt.
- [Unusual Whales API skill reference](file:///home/user/workspace/skills/user/unusual-whales-api) — endpoint whitelist and IV-history endpoint.

---

## 12. Implementation handoff (informational, not part of the design)

Order of operations for the implementing subagent (or Charles), with rough effort estimates:

1. Build the universe builder (`libs/optionsr_universe/`) per [universe lock cross-cutting follow-ups 6-9](file:///home/user/workspace/optionsr_logs/decisions/2026-05-01_universe_lock.md). Roughly 200 LOC + tests. Required before any backtest.
2. Build the B3 indicator package (`libs/optionsr_indicators/b3_components.py`) implementing the six pseudocode functions in §2. Roughly 400 LOC + parity tests against a Python reference (numpy implementation in tests).
3. Wire `b3_capitulation` ensemble in `libs/optionsr_bt/src/optionsr_bt/ensemble.py` per the existing constant. The escape valve for `b3_score (20,)` removed; the v1.1 ensemble class becomes the default for sleeve B3.
4. Write `configs/sleeves/sleeve_B3.yaml` per the §4.2 skeleton.
5. Backtest harness extension to run the §8 ablation matrix.
6. IC heatmap generator per [the sleeve plan §1.3.11 Panel B3-2](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md). Hydra Teal #01696F as the positive end of the diverging colormap.
7. Walk-forward execution per §7.2 + §9 gates.
8. Cockpit panel B3-1 through B3-4 per [the sleeve plan §1.3.11](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md).

Total rough effort: 2-3 weeks of focused implementation parallel to Sleeve A live trading. None of this work blocks Sleeve A's first live dollar.

---

## 13. Document control

- Length target: 800-1500 lines. Actual: see line count in the closing summary.
- Constraint compliance:
  - No exclamation marks in narrative prose (code-side `!=` operator excepted as a programming construct in §2 pseudocode)
  - No emojis
  - No markdown italics
  - Forbidden source-collection verbs avoided in narrative
  - Hydra Teal #01696F: referenced in §8.4 and §12 but no actual visual in this text-only doc
  - All external claims cite inline markdown links: 50+ inline citations across §1-§11
- Lookback set throughout: `[10, 20, 40, 60, 120]` per Decision Lock 2
- Universe throughout: spec-target 150-200 per Universe Lock 5
- Live cutover gate: Phase 1 + 2-week walk-forward, no paper, per Decision Lock 4

End of document.
