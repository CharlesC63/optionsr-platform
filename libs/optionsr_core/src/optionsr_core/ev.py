"""Expected-value math, the SIG Susquehanna six-gate discipline.

Locked rules from ``MASTER_LOG.md``:

1. Six pre-trade EV gates must pass before a trade clears the cockpit submit.
2. EV haircut: assume edge is 50% of estimate; must still be positive.
3. Two-sided self-quote: could you sell this contract at the price you're
   paying for it? If not, why are you taking the trade?
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EVInputs:
    """Inputs to expected-value calculation for a single option trade."""

    win_probability: float
    win_amount: float
    loss_amount: float
    fees: float = 0.0


@dataclass(frozen=True)
class EVResult:
    """Result of expected-value calculation."""

    expected_value: float
    haircut_expected_value: float
    haircut_passes: bool


def expected_value(inputs: EVInputs, haircut: float = 0.5) -> EVResult:
    """Compute EV and the haircut-EV check.

    Args:
        inputs: Win probability, win amount, loss amount, fees.
        haircut: Multiplier applied to the *edge* (not raw EV) to test
            robustness. Default 0.5 (assume edge is half of estimate).

    Returns:
        EVResult with raw EV, haircut EV, and pass/fail flag.

    Raises:
        ValueError: If ``win_probability`` is not in ``[0, 1]``.
    """
    if not 0.0 <= inputs.win_probability <= 1.0:
        raise ValueError(f"win_probability must be in [0, 1], got {inputs.win_probability}")
    p = inputs.win_probability
    w = inputs.win_amount
    loss = inputs.loss_amount
    fees = inputs.fees

    raw_ev = p * w - (1.0 - p) * loss - fees

    # Haircut model: scale the win amount by ``haircut`` (degrades the edge),
    # leave loss + fees intact (worst-case assumption).
    haircut_ev = p * (w * haircut) - (1.0 - p) * loss - fees

    return EVResult(
        expected_value=raw_ev,
        haircut_expected_value=haircut_ev,
        haircut_passes=haircut_ev > 0.0,
    )


def two_sided_self_quote_ok(bid: float, ask: float, fill_price: float) -> bool:
    """Two-sided self-quote check.

    Could you sell this contract at the price you're paying for it?
    Answered as: is the fill price within the bid-ask spread?

    A trade fills near the ask (we are buying); we want to know that if we
    flipped immediately, we would not lose more than the spread. The check
    passes if the fill is no worse than midpoint plus a tolerance.

    Args:
        bid: Current bid.
        ask: Current ask.
        fill_price: Price you're filling at (typically near the ask for a buy).

    Returns:
        True if fill is at or better than the midpoint of the spread.
    """
    if ask < bid:
        raise ValueError(f"ask ({ask}) must be >= bid ({bid})")
    midpoint = (bid + ask) / 2.0
    return fill_price <= midpoint
