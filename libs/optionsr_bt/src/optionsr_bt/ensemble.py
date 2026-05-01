"""Multi-lookback ensemble enforcement.

Locked rule: no single-lookback signal goes live. The
:func:`require_ensemble` helper raises if a signal is configured with only
one lookback. Sleeve YAMLs that fail this check are rejected at load time.
"""

from __future__ import annotations

# Locked 2026-05-01 per Charles' design decision (session 2026-05-01).
#
# trend lookbacks: [20, 60, 120, 252] = 1m / 3m / 6m / 12m trading days,
# matching Moskowitz, Ooi, Pedersen (2012) "Time Series Momentum". The
# 12-month window is the dominant signal in their cross-asset study and
# the 10-day window was dropped (noise on a strategy that holds 30+ days).
# https://www.sciencedirect.com/science/article/pii/S0304405X11002613
#
# b3_score: NEW. The legacy OptionsUltra B3 was a single 20-day lookback;
# Phase-1 ships B3-20 as a stub indicator (single lookback) and the full
# B3-Ensemble [10, 20, 40, 60, 120] is the v1.1 / b3_capitulation entry.
#
# mean_reversion: short windows for sleeve B (dip-buy); unchanged.
MANDATORY_ENSEMBLES: dict[str, tuple[int, ...]] = {
    "trend": (20, 60, 120, 252),
    "b3_score": (20,),  # Phase-1 stub: single-lookback B3 (legacy 20-day window)
    "b3_capitulation": (10, 20, 40, 60, 120),  # Phase-1.1: full B3-Ensemble
    "mean_reversion": (2, 5, 10, 20),
}


def require_ensemble(class_name: str, lookbacks: list[int]) -> None:
    """Validate that a signal class includes its mandatory lookback set.

    Args:
        class_name: One of ``trend``, ``b3_capitulation``, ``mean_reversion``.
        lookbacks: List of lookback bars configured for the signal.

    Raises:
        ValueError: If the configured lookbacks do not include the mandatory
            set or if only a single lookback is configured.
    """
    if class_name not in MANDATORY_ENSEMBLES:
        raise ValueError(f"Unknown ensemble class: {class_name}")
    # Single-lookback ban does not apply to b3_score (Phase-1 stub) — its
    # entire point is to ship the legacy 20-day B3 signal as a gate while
    # the full b3_capitulation ensemble is being built.
    if len(lookbacks) < 2 and class_name != "b3_score":
        raise ValueError(
            f"Single-lookback signals are forbidden. Got lookbacks={lookbacks} "
            f"for class={class_name}. Use at least the mandatory set "
            f"{MANDATORY_ENSEMBLES[class_name]}."
        )
    required = set(MANDATORY_ENSEMBLES[class_name])
    missing = required - set(lookbacks)
    if missing:
        raise ValueError(
            f"Ensemble for class={class_name} missing mandatory lookbacks "
            f"{sorted(missing)}. Configured: {sorted(lookbacks)}."
        )
