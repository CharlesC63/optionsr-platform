"""Kelly sizer with locked tier discipline.

Locked rules:

* Eighth-Kelly       — research / 0-100 trades
* Quarter-Kelly      — 100+ trades
* Half-Kelly         — 250+ trades AND Sharpe > 1.5
* Three-quarter-Kelly — 500+ trades AND Sharpe > 2.0 AND drawdown < 15%
* Full-Kelly         — never

The tier transitions are enforced by :func:`select_kelly_tier`. The fraction
returned is then applied to the raw Kelly fraction in :func:`kelly_fraction`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class KellyTier(str, Enum):
    """Kelly sizing tiers in growth-aggressive but bounded form."""

    EIGHTH = "eighth"
    QUARTER = "quarter"
    HALF = "half"
    THREE_QUARTER = "three_quarter"


_TIER_FRACTIONS: dict[KellyTier, float] = {
    KellyTier.EIGHTH: 1.0 / 8.0,
    KellyTier.QUARTER: 1.0 / 4.0,
    KellyTier.HALF: 1.0 / 2.0,
    KellyTier.THREE_QUARTER: 3.0 / 4.0,
}


@dataclass(frozen=True)
class TierStats:
    """Track-record statistics needed to authorize a tier transition."""

    trades: int
    sharpe: float
    max_drawdown: float


def select_kelly_tier(stats: TierStats) -> KellyTier:
    """Select the highest Kelly tier the track record currently authorizes.

    Args:
        stats: Live trade count, Sharpe, and max drawdown (positive number,
            e.g. ``0.12`` for a 12% drawdown).

    Returns:
        The highest authorized :class:`KellyTier`.
    """
    if stats.trades >= 500 and stats.sharpe > 2.0 and stats.max_drawdown < 0.15:
        return KellyTier.THREE_QUARTER
    if stats.trades >= 250 and stats.sharpe > 1.5:
        return KellyTier.HALF
    if stats.trades >= 100:
        return KellyTier.QUARTER
    return KellyTier.EIGHTH


def kelly_fraction(
    win_probability: float,
    win_loss_ratio: float,
    tier: KellyTier,
) -> float:
    """Compute the recommended fraction of bankroll to risk on a trade.

    Uses the "b/p/q" Kelly form: ``f* = (b * p - q) / b`` where ``b`` is
    the win/loss ratio, ``p`` is the win probability, and ``q = 1 - p``.
    The result is then multiplied by the tier fraction. Fractions <= 0
    are clamped to 0 (do not size the trade).

    Args:
        win_probability: ``p`` in ``[0, 1]``.
        win_loss_ratio: Ratio of win amount to loss amount, must be > 0.
        tier: Kelly sizing tier.

    Returns:
        Fraction of bankroll to risk, in ``[0, 1]``.
    """
    if not 0.0 <= win_probability <= 1.0:
        raise ValueError(f"win_probability must be in [0, 1], got {win_probability}")
    if win_loss_ratio <= 0.0:
        raise ValueError(f"win_loss_ratio must be > 0, got {win_loss_ratio}")
    p = win_probability
    q = 1.0 - p
    b = win_loss_ratio

    raw = (b * p - q) / b
    raw = max(raw, 0.0)
    return raw * _TIER_FRACTIONS[tier]
