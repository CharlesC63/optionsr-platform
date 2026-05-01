"""Multi-lookback ensemble enforcement.

Locked rule: no single-lookback signal goes live. The
:func:`require_ensemble` helper raises if a signal is configured with only
one lookback. Sleeve YAMLs that fail this check are rejected at load time.
"""

from __future__ import annotations

MANDATORY_ENSEMBLES: dict[str, tuple[int, ...]] = {
    "trend": (10, 20, 60, 120, 252),
    "b3_capitulation": (10, 20, 40, 60, 120),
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
    if len(lookbacks) < 2:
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
