"""B3-Ensemble indicator — Phase 1.1.

Computes the six B3 components across five lookbacks `[10, 20, 40, 60, 120]`
and aggregates them with equal-weight (1/N) into a single ensemble score.

Components (per Sleeve B3-Ensemble research design §2):

1. ``trend_zscore``         — return / volatility (rolling annualized Sharpe-like)
2. ``persistence_count``    — consecutive same-sign bars / weeks
3. ``drawdown_depth``       — % from rolling peak (B3 fires on capitulation)
4. ``volume_confirmation``  — relative-volume z-score vs 20-bar baseline
5. ``sector_breadth``       — % of sector members with same trend sign
6. ``iv_regime_percentile`` — IV rank vs trailing 252-day window

Per Decision Locks 7-11 (2026-05-01):

* Q1 → IV rank ceiling **0.85**          (Bakshi-Kapadia 2003 long-premium friction)
* Q2 → Sector breadth floor **0.50** flat (simpler, less calibration risk)
* Q3 → Universe = spec-target **150-200 + 11 sector ETFs**
* Q4 → Score threshold = **fixed 12.0** (deterministic, auditable)
* Q5 → Aggregation = **equal-weight 1/N** (DeMiguel-Garlappi-Uppal 2009)

References
~~~~~~~~~~
* Moskowitz, Ooi, Pedersen (2012) "Time Series Momentum"
  https://www.sciencedirect.com/science/article/pii/S0304405X11002613
* Jegadeesh, Titman (1993) "Returns to Buying Winners and Selling Losers"
  https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.1993.tb04702.x
* DeMiguel, Garlappi, Uppal (2009) "Optimal Versus Naive Diversification"
  https://academic.oup.com/rfs/article-abstract/22/5/1915/1592901
* Bakshi, Kapadia (2003) "Delta-Hedged Gains and the Negative Market Volatility Risk Premium"
  https://academic.oup.com/rfs/article-abstract/16/2/527/1579962
* Lopez de Prado (2018) "Advances in Financial Machine Learning" ch.3
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

# Locked lookback set per Decision Lock 2 + B3 research design §3.
DEFAULT_LOOKBACKS: tuple[int, ...] = (10, 20, 40, 60, 120)

# Locked thresholds per Decision Locks 7-11 (2026-05-01).
DEFAULT_IV_RANK_CEILING: float = 0.85
DEFAULT_SECTOR_BREADTH_FLOOR: float = 0.50
DEFAULT_ENSEMBLE_THRESHOLD: float = 12.0


@dataclass(frozen=True)
class B3Score:
    """Per-bar B3-Ensemble output.

    Attributes:
        ensemble_score: Equal-weight average across all six components and
            all five lookbacks. Dimensionless. Higher = stronger capitulation
            setup. Threshold for entry is :data:`DEFAULT_ENSEMBLE_THRESHOLD`.
        components_by_lookback: Dict keyed by lookback (10, 20, 40, 60, 120)
            mapping to each component value at that lookback.
        gate_iv_rank: IV rank in [0, 1]. Used only as a hard gate; the score
            itself does not penalize high IV (the call-debit-spread structure
            handles that).
        gate_sector_breadth: % of sector members above their own 60d MA.
            Used as a hard gate.
    """

    ensemble_score: float
    components_by_lookback: dict[int, dict[str, float]]
    gate_iv_rank: float
    gate_sector_breadth: float


def _trend_zscore(close: pd.Series, lookback: int) -> pd.Series:
    """Volatility-adjusted return over `lookback` bars.

    z = (log(C_t / C_{t-L})) / (sigma * sqrt(L))

    where sigma is the rolling stdev of 1-bar log returns. This is the
    Moskowitz-Ooi-Pedersen 2012 t-stat construction with sign preserved.
    Negative values indicate downward trend (the regime B3 cares about).
    """
    log_ret = np.log(close).diff()
    cum = np.log(close / close.shift(lookback))
    vol = log_ret.rolling(lookback, min_periods=max(2, lookback // 2)).std()
    z = cum / (vol * np.sqrt(lookback))
    return z.fillna(0.0)


def _persistence_count(close: pd.Series, lookback: int) -> pd.Series:
    """Count of consecutive same-sign bars within the trailing `lookback`.

    For B3 (capitulation), we want consecutive DOWN bars. Returns the run
    length of the most recent down-streak, capped at `lookback`.
    """
    diff_sign = np.sign(close.diff()).fillna(0)
    down = (diff_sign < 0).astype(int)
    # Rolling sum of consecutive down bars terminated by an up bar.
    # We compute the streak length ending at each bar.
    streak = down.groupby((down != down.shift()).cumsum()).cumsum()
    return streak.clip(upper=lookback).astype(float)


def _drawdown_depth(close: pd.Series, lookback: int) -> pd.Series:
    """Percent decline from rolling `lookback` peak.

    Positive values mean further drawdown (worse). For B3, larger
    drawdown = stronger capitulation candidate. Returned as a positive
    fraction in [0, 1+].
    """
    peak = close.rolling(lookback, min_periods=1).max()
    dd = (peak - close) / peak
    return dd.clip(lower=0.0).fillna(0.0)


def _volume_confirmation(volume: pd.Series, lookback: int) -> pd.Series:
    """Z-score of current volume vs trailing `lookback` baseline.

    For B3 we want HIGH volume on the down move (capitulation = forced
    selling). The z-score is signed and we take its raw value.
    """
    mu = volume.rolling(lookback, min_periods=max(2, lookback // 2)).mean()
    sd = volume.rolling(lookback, min_periods=max(2, lookback // 2)).std()
    z = (volume - mu) / sd.replace(0.0, np.nan)
    return z.fillna(0.0)


def _sector_breadth(sector_close: pd.DataFrame, lookback: int) -> pd.Series:
    """% of sector members trading below their own `lookback` MA.

    For B3 (capitulation), we want sector-wide weakness. Sector breadth
    here is the FRACTION of sector members below their own MA — the
    inverse of the conventional bullish-breadth indicator.

    Args:
        sector_close: DataFrame indexed by timestamp, columns = ticker.
        lookback: MA window in bars.

    Returns:
        Series in [0, 1] where 1.0 = every sector member below its MA.
    """
    if sector_close.empty:
        return pd.Series(dtype=float)
    ma = sector_close.rolling(lookback, min_periods=max(2, lookback // 4)).mean()
    below = (sector_close < ma).astype(float)
    return below.mean(axis=1).fillna(0.0)


def _iv_regime_percentile(iv_atm: pd.Series, lookback_bars: int = 252) -> pd.Series:
    """IV rank vs trailing `lookback_bars` (default 252 trading days).

    Standard rank (not z-score):

        rank = (IV_t - min(IV_{t-N..t})) / (max(IV_{t-N..t}) - min(IV_{t-N..t}))

    For B3 entries, this is GATED at :data:`DEFAULT_IV_RANK_CEILING` (0.85);
    above that, call-debit-spreads are required (handled in decision engine).
    """
    if iv_atm.empty:
        return pd.Series(dtype=float)
    lo = iv_atm.rolling(lookback_bars, min_periods=20).min()
    hi = iv_atm.rolling(lookback_bars, min_periods=20).max()
    rank = (iv_atm - lo) / (hi - lo).replace(0.0, np.nan)
    return rank.clip(0.0, 1.0).fillna(0.5)


class B3Ensemble:
    """B3-Ensemble indicator — capitulation reversal signal.

    Sleeve B3 fires on multi-horizon agreement that price is in capitulation:
    deep drawdown, persistent down-streak, high relative volume, broad sector
    weakness. The ensemble averages six components across five lookbacks
    (equal-weight per Decision Lock 11 / Q5).

    Example:
        >>> ind = B3Ensemble()
        >>> bars = ohlcv_df  # required cols: close, volume
        >>> sectors = sector_close_df  # cols = sector member tickers
        >>> iv = atm_iv_series
        >>> scores = ind.compute(bars, sectors, iv)
        >>> for ts, s in scores.items():
        ...     if s.ensemble_score >= 12.0 and s.gate_iv_rank <= 0.85:
        ...         print(ts, "B3 fires")
    """

    def __init__(
        self,
        lookbacks: tuple[int, ...] = DEFAULT_LOOKBACKS,
        iv_rank_ceiling: float = DEFAULT_IV_RANK_CEILING,
        sector_breadth_floor: float = DEFAULT_SECTOR_BREADTH_FLOOR,
        ensemble_threshold: float = DEFAULT_ENSEMBLE_THRESHOLD,
    ) -> None:
        self.lookbacks = tuple(sorted(lookbacks))
        self.iv_rank_ceiling = iv_rank_ceiling
        self.sector_breadth_floor = sector_breadth_floor
        self.ensemble_threshold = ensemble_threshold

    def compute(
        self,
        bars: pd.DataFrame,
        sector_close: pd.DataFrame | None = None,
        iv_atm: pd.Series | None = None,
    ) -> dict[pd.Timestamp, B3Score]:
        """Compute B3-Ensemble scores per bar.

        Args:
            bars: OHLCV DataFrame indexed by timestamp. Required columns:
                ``close``, ``volume``.
            sector_close: Optional. DataFrame of close prices for sector
                members, indexed by the same timestamps as ``bars``.
                Columns are tickers. If None, sector breadth defaults to 0.5
                (neutral) and the breadth gate is auto-passed.
            iv_atm: Optional. Series of ATM IV by timestamp. If None, IV
                rank defaults to 0.5 (neutral) and the IV gate is auto-passed.

        Returns:
            Dict mapping timestamp to :class:`B3Score`.

        Raises:
            ValueError: If required columns are missing from ``bars``.
        """
        required = {"close", "volume"}
        missing = required - set(bars.columns)
        if missing:
            raise ValueError(f"B3Ensemble.compute: bars missing columns {missing}")

        close = bars["close"]
        volume = bars["volume"]

        # Compute each component at each lookback.
        components_per_lookback: dict[int, dict[str, pd.Series]] = {}
        for lb in self.lookbacks:  # — `lb` short for lookback, intentional
            components_per_lookback[lb] = {
                "trend_zscore": -_trend_zscore(close, lb),  # invert: B3 wants negative trend
                "persistence_count": _persistence_count(close, lb),
                "drawdown_depth": _drawdown_depth(close, lb) * 100,  # scale to ~10s
                "volume_confirmation": _volume_confirmation(volume, lb),
                "sector_breadth": (
                    _sector_breadth(sector_close, lb) * 10
                    if sector_close is not None and not sector_close.empty
                    else pd.Series(5.0, index=close.index)
                ),
            }

        # IV rank is one shared component (not per-lookback).
        if iv_atm is not None and not iv_atm.empty:
            iv_rank = _iv_regime_percentile(iv_atm.reindex(close.index), 252)
            # Component value: invert and scale (B3 prefers low-to-mid IV
            # for the long-premium structure; high IV is GATED, not scored).
            iv_component = (1.0 - iv_rank) * 10
        else:
            iv_rank = pd.Series(0.5, index=close.index)
            iv_component = pd.Series(5.0, index=close.index)

        # Ensemble = equal-weight (1/N) average of all components across all lookbacks.
        # 5 lookbacks x 5 per-lookback components + 1 shared IV component = 26 terms.
        n_terms = len(self.lookbacks) * 5 + 1
        score = pd.Series(0.0, index=close.index)
        for lb in self.lookbacks:
            for series in components_per_lookback[lb].values():
                score = score + series.fillna(0.0)
        score = score + iv_component.fillna(0.0)
        score = score / n_terms

        # Sector breadth gate (latest lookback).
        latest_breadth = (
            _sector_breadth(sector_close, max(self.lookbacks))
            if sector_close is not None and not sector_close.empty
            else pd.Series(self.sector_breadth_floor + 0.01, index=close.index)
        )

        # Build per-bar dict.
        out: dict[pd.Timestamp, B3Score] = {}
        for ts in close.index:
            comps_at_ts: dict[int, dict[str, float]] = {}
            for lb in self.lookbacks:
                comps_at_ts[lb] = {
                    name: float(series.loc[ts]) if ts in series.index else 0.0
                    for name, series in components_per_lookback[lb].items()
                }
            out[ts] = B3Score(
                ensemble_score=float(score.loc[ts]) if ts in score.index else 0.0,
                components_by_lookback=comps_at_ts,
                gate_iv_rank=float(iv_rank.loc[ts]) if ts in iv_rank.index else 0.5,
                gate_sector_breadth=(
                    float(latest_breadth.loc[ts])
                    if ts in latest_breadth.index
                    else self.sector_breadth_floor + 0.01
                ),
            )
        return out

    def fires(self, score: B3Score) -> bool:
        """Check whether B3 should fire at this bar.

        All three conditions must be met:

        1. ``ensemble_score >= ensemble_threshold`` (default 12.0)
        2. ``gate_iv_rank <= iv_rank_ceiling``       (default 0.85)
        3. ``gate_sector_breadth >= sector_breadth_floor`` (default 0.50)
        """
        return (
            score.ensemble_score >= self.ensemble_threshold
            and score.gate_iv_rank <= self.iv_rank_ceiling
            and score.gate_sector_breadth >= self.sector_breadth_floor
        )
