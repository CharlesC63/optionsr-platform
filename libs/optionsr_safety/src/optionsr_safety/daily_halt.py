"""Daily auto-halt.

Locked rule 9: Risk Agent auto-disables all sleeves if daily P&L hits
-2% ($120 on $6K). Re-enable is manual.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DailyHaltDecision:
    """Decision returned by ``DailyHalt.evaluate``."""

    halt: bool
    daily_pnl_usd: float
    threshold_usd: float
    reason: str


class DailyHalt:
    """Daily P&L halt evaluator.

    Pure function over (current equity, starting equity for the day).
    The Risk Agent calls :meth:`evaluate` on every position update and
    triggers the kill switch when ``halt is True``.
    """

    def __init__(self, threshold_pct: float = 0.02) -> None:
        if not 0.0 < threshold_pct <= 1.0:
            raise ValueError(f"threshold_pct must be in (0, 1], got {threshold_pct}")
        self._threshold_pct = threshold_pct

    def evaluate(self, day_open_equity_usd: float, current_equity_usd: float) -> DailyHaltDecision:
        """Return halt decision based on intraday P&L."""
        if day_open_equity_usd <= 0:
            raise ValueError(f"day_open_equity_usd must be > 0, got {day_open_equity_usd}")
        threshold_usd = day_open_equity_usd * self._threshold_pct
        daily_pnl_usd = current_equity_usd - day_open_equity_usd
        halt = daily_pnl_usd <= -threshold_usd
        reason = (
            f"daily P&L {daily_pnl_usd:.2f} USD breached "
            f"-{threshold_usd:.2f} USD threshold "
            f"({self._threshold_pct:.1%} of {day_open_equity_usd:.2f} USD)"
            if halt
            else "within threshold"
        )
        return DailyHaltDecision(
            halt=halt,
            daily_pnl_usd=daily_pnl_usd,
            threshold_usd=threshold_usd,
            reason=reason,
        )
