"""Deterministic synthetic OHLCV fixtures.

Used by tests AND by the cockpit demo replay path. Generates a seeded
random walk with optional injected regime shifts so the backtest engine
can be exercised end-to-end without any network or vendor dependency.

The output panel is a ``pandas.DataFrame`` with columns ``open``, ``high``,
``low``, ``close``, ``volume`` and a UTC ``DatetimeIndex`` named ``ts``.
This is the canonical bar shape consumed by every other module in this
package.

Phase-2 hook: when Massive / IBKR historical data is wired up, the real
``data_loader.load_bars`` should return the **same** shape so synthetic
and real backtests are interchangeable downstream of the loader.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

# 5-minute bars: 6.5 hour RTH session = 78 bars per trading day.
BARS_PER_DAY_5M = 78
SECONDS_PER_BAR_5M = 300


@dataclass(frozen=True)
class FixtureConfig:
    """Configuration for the synthetic OHLCV generator.

    Attributes:
        symbol: Symbol label (purely cosmetic; the loader carries it forward).
        trading_days: Number of synthetic trading days to emit.
        bars_per_day: Bars per RTH session (default 78 for 5-minute bars).
        seconds_per_bar: Seconds between bars (default 300 for 5m).
        start_price: First-bar open price.
        seed: Deterministic RNG seed.
        regime_shifts: Tuple of (bar_index, drift) pairs. At each
            ``bar_index`` the per-bar drift switches to ``drift``. Use a
            mix of positive and negative drifts to inject a synthetic
            trend-up / chop / trend-down sequence so the indicator stack
            actually fires in the test.
        anchor_ts: First-bar timestamp. Default uses a fixed historical
            UTC timestamp so the data is reproducible across runs.
    """

    symbol: str = "NVDA"
    trading_days: int = 30
    bars_per_day: int = BARS_PER_DAY_5M
    seconds_per_bar: int = SECONDS_PER_BAR_5M
    start_price: float = 880.0
    seed: int = 0xC0FFEE
    regime_shifts: tuple[tuple[int, float], ...] = (
        (0, 0.20),  # initial up-drift — gives EMA stack time to align
        (300, -0.10),  # pullback to re-arm pullback-to-EMA trigger
        (500, 0.25),  # strong rally
        (800, -0.08),  # consolidate
        (1000, 0.22),
        (1300, -0.10),
        (1500, 0.28),
        (1800, -0.12),
        (2000, 0.18),
    )
    anchor_ts_iso: str = "2026-03-03 13:30:00"
    anchor_tz: str = "UTC"

    @property
    def anchor_ts(self) -> pd.Timestamp:
        """Resolve the anchor timestamp lazily (avoids RUF009 dataclass call)."""
        return pd.Timestamp(self.anchor_ts_iso, tz=self.anchor_tz)


def _rng(seed: int) -> np.random.Generator:
    """Construct a deterministic numpy ``Generator``."""
    return np.random.default_rng(seed)


def generate_ohlcv(config: FixtureConfig | None = None) -> pd.DataFrame:
    """Generate a synthetic OHLCV panel.

    Args:
        config: Optional :class:`FixtureConfig`. If omitted, defaults are
            used (NVDA-like 30 trading days x 78 5-minute bars).

    Returns:
        DataFrame indexed by UTC ``DatetimeIndex`` (named ``ts``) with
        columns ``open``, ``high``, ``low``, ``close``, ``volume``.
        Row count = ``trading_days * bars_per_day``.
    """
    cfg = config or FixtureConfig()
    rng = _rng(cfg.seed)
    total_bars = cfg.trading_days * cfg.bars_per_day

    # Build a per-bar drift schedule from the regime shifts.
    drifts = np.full(total_bars, cfg.regime_shifts[0][1] if cfg.regime_shifts else 0.0)
    for shift_idx, drift in cfg.regime_shifts:
        if 0 <= shift_idx < total_bars:
            drifts[shift_idx:] = drift

    # Independent shock per bar with slight autocorrelation via a simple
    # AR(1) trend term. This produces realistic "trend then chop" series.
    shocks = rng.standard_normal(total_bars) * 1.4
    trend = np.zeros(total_bars)
    if total_bars > 0:
        trend[0] = 0.0
        for i in range(1, total_bars):
            trend[i] = 0.6 * trend[i - 1] + 0.4 * (drifts[i] + shocks[i] * 0.25)

    closes = np.empty(total_bars)
    closes[0] = cfg.start_price
    for i in range(1, total_bars):
        closes[i] = max(50.0, closes[i - 1] + drifts[i] + shocks[i] + trend[i] * 0.15)

    opens = np.empty(total_bars)
    opens[0] = cfg.start_price
    opens[1:] = closes[:-1]

    high_extra = np.abs(rng.standard_normal(total_bars)) * 0.8
    low_extra = np.abs(rng.standard_normal(total_bars)) * 0.8
    highs = np.maximum(opens, closes) + high_extra
    lows = np.minimum(opens, closes) - low_extra
    # Volume: baseline + bursts on big-shock bars (so volume confluence checks
    # have something to register).
    base_volume = 20_000.0
    burst = np.abs(closes - opens) * 4_500.0
    noise = rng.uniform(0.0, 80_000.0, size=total_bars)
    volumes = (base_volume + burst + noise).round().astype(np.int64)

    # Timestamps — RTH-only: bar i is anchor + day_index*86400 + bar_in_day*step.
    indices = np.arange(total_bars)
    days = indices // cfg.bars_per_day
    bar_in_day = indices % cfg.bars_per_day
    ts_seconds = int(cfg.anchor_ts.timestamp()) + days * 86400 + bar_in_day * cfg.seconds_per_bar
    index = pd.to_datetime(ts_seconds, unit="s", utc=True)
    index.name = "ts"

    df = pd.DataFrame(
        {
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
        },
        index=index,
    )
    return df


def default_nvda_5m_30d() -> pd.DataFrame:
    """Return the canonical demo fixture used by tests + cockpit replay."""
    return generate_ohlcv(FixtureConfig())
