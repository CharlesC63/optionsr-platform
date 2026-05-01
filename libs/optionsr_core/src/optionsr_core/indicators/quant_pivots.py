"""Quant Pivots — volatility-adjusted period pivot levels.

This is **not** classic floor-trader pivot math. Quant Pivots are
volatility-adjusted percentage projections off the period open, computed
from the rolling distribution of historical period up/down moves.

Source math (from ``charles_tos_indicators_source.md`` section 1):

.. code-block:: text

    periodOpen   = open(analysisPeriod)
    up           = 100 * (high[1] - open[1]) / close[1]    # % up move per period
    aveUp        = SMA(up, calculationPeriod)
    upSD         = StDev(up, calculationPeriod) * H2L2_SD

    H1 = periodOpen + (aveUp / 100) * periodOpen
    H2 = periodOpen + ((aveUp + upSD) / 100) * periodOpen

    down         = 100 * |open[1] - low[1]| / close[1]
    aveDown      = SMA(down, calculationPeriod)
    downSD       = StDev(down, calculationPeriod)

    L1 = periodOpen - (aveDown / 100) * periodOpen
    L2 = periodOpen - ((aveDown + downSD) / 100) * periodOpen

Defaults:
    calculation_period = 30 (daily/weekly/monthly), 10 (quarterly/yearly)
    h2_l2_sd = 1.0

Parameter rationale:
    The TOS source uses 30 for "Day"/"Week"/"Month" framing and 10 for
    "Quarter"/"Year" because those higher aggregations have far fewer
    historical periods. Since this Python port operates per bar (each bar
    is treated as one period — so on a daily chart, `period_open` is
    today's open and the rolling stats run on the prior 30 daily bars),
    we expose ``calculation_period`` as a parameter and default to 30.
    Callers operating on quarterly or yearly bars should override to 10.

    ``h2_l2_sd`` is the multiplier applied to the standard deviation of
    historical up/down moves. The TOS source defaults this to 1.0 (so
    H2/L2 sit at +/-1 SD beyond the average move). Per the source:
    "H2 break = >1 SD beyond average up move = trend extension regime".

Implementation notes:
    * Fully vectorized. The "periodOpen" is the *current* bar's open;
      the rolling SMA / StDev windows run on the prior bar's % moves
      (note the ``[1]`` lookback in the TOS pseudocode — the up/down
      sample at bar t is computed from bar t-1's OHLC). This avoids
      look-ahead bias: at the open of period t we know nothing about
      period t's high/low yet.
    * On daily charts each bar is one period. For higher aggregations
      (week, month), resample upstream and pass the resulting OHLC frame.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from optionsr_core.indicators._base import Indicator, IndicatorResult


@dataclass(frozen=True)
class QuantPivotsParams:
    """Parameters for Quant Pivots.

    Attributes:
        calculation_period: Rolling window for the SMA / StDev of period
            up/down moves. Default 30 (TOS default for Day/Week/Month).
            Use 10 for Quarter/Year aggregations.
        h2_l2_sd: Multiplier applied to the up/down move StDev when
            constructing H2/L2 levels. Default 1.0 per TOS source.
    """

    calculation_period: int = 30
    h2_l2_sd: float = 1.0


class QuantPivots(Indicator):
    """Quant Pivots — volatility-adjusted % projections off period open.

    Output values:
        ``period_open`` — the same series as the metadata key, exposed as
        ``IndicatorResult.values`` for convenience. Use the metadata for
        the actual H1/H2/L1/L2 levels.

    Metadata:
        ``h1``, ``h2``, ``l1``, ``l2``: the four projected pivot levels.
        ``period_open``: the period's open (current bar's open).
        ``ave_up``, ``up_sd``, ``ave_down``, ``down_sd``: rolling stats.
    """

    name = "Quant Pivots"

    def __init__(self, params: QuantPivotsParams | None = None) -> None:
        self.params = params or QuantPivotsParams()

    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        self._validate_ohlcv(df)
        p = self.params
        n = p.calculation_period

        open_ = df["open"].astype(float)
        high = df["high"].astype(float)
        low = df["low"].astype(float)
        close = df["close"].astype(float)

        # % up/down moves measured at each historical period. These use the
        # *prior* bar's OHLC (the TOS [1] lookback) so that at the open of
        # period t the rolling stats only depend on history t-1 and earlier.
        prior_high = high.shift(1)
        prior_low = low.shift(1)
        prior_open = open_.shift(1)
        prior_close = close.shift(1)

        # Guard against div-by-zero on flat-close bars.
        prior_close_nz = prior_close.where(prior_close != 0.0)

        up = 100.0 * (prior_high - prior_open) / prior_close_nz
        down = 100.0 * (prior_open - prior_low).abs() / prior_close_nz

        ave_up = up.rolling(window=n, min_periods=n).mean()
        up_sd = up.rolling(window=n, min_periods=n).std(ddof=1) * p.h2_l2_sd

        ave_down = down.rolling(window=n, min_periods=n).mean()
        down_sd = down.rolling(window=n, min_periods=n).std(ddof=1)

        period_open = open_

        h1 = period_open + (ave_up / 100.0) * period_open
        h2 = period_open + ((ave_up + up_sd) / 100.0) * period_open
        l1 = period_open - (ave_down / 100.0) * period_open
        l2 = period_open - ((ave_down + down_sd) / 100.0) * period_open

        for s, name in (
            (h1, "h1"),
            (h2, "h2"),
            (l1, "l1"),
            (l2, "l2"),
            (period_open, "period_open"),
            (ave_up, "ave_up"),
            (up_sd, "up_sd"),
            (ave_down, "ave_down"),
            (down_sd, "down_sd"),
        ):
            s.name = name

        # Primary "values" output: just the period_open. The H1/H2/L1/L2
        # levels are the actual signal — exposed via metadata.
        values = period_open.copy()
        values.name = "quant_pivots_period_open"

        return IndicatorResult(
            name=self.name,
            values=values,
            metadata={
                "h1": h1,
                "h2": h2,
                "l1": l1,
                "l2": l2,
                "period_open": period_open,
                "ave_up": ave_up,
                "up_sd": up_sd,
                "ave_down": ave_down,
                "down_sd": down_sd,
            },
            params={
                "calculation_period": p.calculation_period,
                "h2_l2_sd": p.h2_l2_sd,
            },
        )
