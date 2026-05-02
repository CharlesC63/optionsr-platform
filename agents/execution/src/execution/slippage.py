"""Slippage measurement.

For every fill, compute slippage as ``fill_price - expected_mid`` per combo,
expressed both in dollars and as a fraction of expected_mid. Maintain a
rolling window of measurements per sleeve so the agent can compute
mean / median / p95 slippage stats on demand (Monitor uses these to detect
capacity erosion).

Sign convention (to match schema ``slippage_dollars`` and ``slippage_per_combo``):

    BUY combo  → positive slippage = paid more than mid (worse)
    SELL combo → positive slippage = received less than mid (worse)

That is, slippage is signed *against the trader*. The agent flips the sign
for SELL orders before storing so the rolling stats are directionless.
"""

from __future__ import annotations

import datetime
import statistics
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Literal

UTC = datetime.UTC

# Decimals used for output formatting — keep 4dp to match schema patterns.
_FOUR_DP = Decimal("0.0001")


@dataclass(frozen=True)
class SlippageMeasurement:
    """Single slippage observation."""

    trade_id: str
    sleeve_id: str
    underlying: str
    fill_price: str
    expected_mid: str
    slippage_per_combo: str  # signed, dollars per combo (vs trader)
    slippage_pct: str  # signed, fraction of mid
    quantity: int
    fill_exchange_ts: datetime.datetime
    bid_ask_spread_at_fill: str | None = None


def _to_decimal(value: str) -> Decimal:
    """Parse a decimal string, raising ValueError on garbage."""
    return Decimal(value)


def _format_4dp(value: Decimal) -> str:
    """Quantise a Decimal to 4dp with banker's rounding."""
    return str(value.quantize(_FOUR_DP, rounding=ROUND_HALF_EVEN))


def compute_slippage(
    *,
    fill_price: str,
    expected_mid: str,
    side: Literal["buy", "sell"],
) -> tuple[str, str]:
    """Return (slippage_per_combo, slippage_pct) as decimal strings.

    Args:
        fill_price: Decimal-string actual fill.
        expected_mid: Decimal-string mid at submission.
        side: ``"buy"`` or ``"sell"`` — combo direction.

    Returns:
        Tuple of (slippage_per_combo, slippage_pct), both signed against
        the trader.

    Raises:
        ValueError: If expected_mid is zero or negative (cannot compute pct).
    """
    fill = _to_decimal(fill_price)
    mid = _to_decimal(expected_mid)
    if mid <= 0:
        raise ValueError(f"expected_mid must be > 0, got {expected_mid!r}")

    raw = fill - mid  # for BUY: positive=paid more=bad
    if side == "sell":
        raw = -raw  # for SELL: received less than mid → positive=bad

    pct = raw / mid
    return _format_4dp(raw), _format_4dp(pct)


def total_slippage_dollars(slippage_per_combo: str, quantity: int) -> str:
    """Return slippage_per_combo * quantity as a 4dp decimal string."""
    return _format_4dp(_to_decimal(slippage_per_combo) * quantity)


@dataclass
class _SleeveStats:
    """Rolling stats for a single sleeve."""

    window: deque[Decimal]


class SlippageTracker:
    """Per-sleeve rolling slippage statistics.

    Use ``record(measurement)`` after every fill, then ``stats(sleeve_id)``
    to retrieve mean/median/p95 of recent slippage observations.

    The window is bounded by ``window_size`` (default 200 fills per sleeve).
    """

    def __init__(self, window_size: int = 200) -> None:
        if window_size < 1:
            raise ValueError("window_size must be >= 1")
        self._window_size = window_size
        self._stats: dict[str, _SleeveStats] = {}
        self._all_measurements: list[SlippageMeasurement] = []

    def record(self, m: SlippageMeasurement) -> None:
        """Record a measurement.

        Adds to per-sleeve rolling window (used for stats) and the global
        history list (used by tests / audit).
        """
        if m.sleeve_id not in self._stats:
            self._stats[m.sleeve_id] = _SleeveStats(window=deque(maxlen=self._window_size))
        self._stats[m.sleeve_id].window.append(_to_decimal(m.slippage_per_combo))
        self._all_measurements.append(m)

    def stats(self, sleeve_id: str) -> dict[str, str | int]:
        """Return aggregate stats for a sleeve (or empty if none seen)."""
        s = self._stats.get(sleeve_id)
        if s is None or not s.window:
            return {"count": 0}
        values = list(s.window)
        floats = [float(v) for v in values]
        out: dict[str, str | int] = {
            "count": len(floats),
            "mean": _format_4dp(Decimal(str(statistics.fmean(floats)))),
            "median": _format_4dp(Decimal(str(statistics.median(floats)))),
            "stdev": (
                _format_4dp(Decimal(str(statistics.pstdev(floats))))
                if len(floats) > 1
                else "0.0000"
            ),
            "min": _format_4dp(min(values)),
            "max": _format_4dp(max(values)),
        }
        if len(floats) >= 20:
            sorted_vals = sorted(floats)
            idx = int(0.95 * (len(sorted_vals) - 1))
            out["p95"] = _format_4dp(Decimal(str(sorted_vals[idx])))
        return out

    def all_measurements(self) -> list[SlippageMeasurement]:
        """Return every recorded measurement (in insertion order)."""
        return list(self._all_measurements)

    def sleeve_ids(self) -> list[str]:
        """Return the list of sleeves with at least one measurement."""
        return list(self._stats.keys())


def build_measurement(
    *,
    trade_id: str,
    sleeve_id: str,
    underlying: str,
    fill_price: str,
    expected_mid: str,
    side: Literal["buy", "sell"],
    quantity: int,
    fill_exchange_ts: datetime.datetime,
    bid_ask_spread_at_fill: str | None = None,
) -> SlippageMeasurement:
    """Convenience: compute slippage and return a fully-populated measurement."""
    sl, pct = compute_slippage(
        fill_price=fill_price,
        expected_mid=expected_mid,
        side=side,
    )
    return SlippageMeasurement(
        trade_id=trade_id,
        sleeve_id=sleeve_id,
        underlying=underlying,
        fill_price=fill_price,
        expected_mid=expected_mid,
        slippage_per_combo=sl,
        slippage_pct=pct,
        quantity=quantity,
        fill_exchange_ts=fill_exchange_ts,
        bid_ask_spread_at_fill=bid_ask_spread_at_fill,
    )


__all__ = [
    "SlippageMeasurement",
    "SlippageTracker",
    "build_measurement",
    "compute_slippage",
    "total_slippage_dollars",
]


# Keep Iterable import for type-checker introspection of optional helpers.
_ = Iterable
