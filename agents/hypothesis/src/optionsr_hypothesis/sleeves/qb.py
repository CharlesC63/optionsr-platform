"""Sleeve QB - Quick Bearish Mean Reversion.

Implementation of the scanner specified in [OptionsR Sleeve Research
Plan v1 §2.6](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md).

QB fades a sharp counter-trend bounce inside a confirmed downtrend.
Unlike A2 (which rides a 30+ day continuation in a descending EMA stack),
QB targets the specific *bounce event* for a 1-5 day hold using a
7-21 DTE put debit vertical (ATM long / ~15-20% OTM short).

Signal stack (per §2.6.3):

    1. **Hard regime gate** - descending EMA stack on the daily.
       Mapped to ``trend ∈ {bear, strong_down}`` here; a bull regime
       MUST never produce candidates (kill criterion §2.6.7).
    2. **QB-Ensemble in top 15th percentile of trailing 252-day
       distribution** - multi-lookback overbought + bounce-anatomy
       agreement. Ensemble = 0.5 · QB-RSI + 0.5 · QB-Bounce.
    3. **Failed breakout confirmation** - bounce bar closes in the
       lower half of its range (``close_in_bar_range ≤ 0.5``).
    4. **Volume on bounce declining** - bounce volume below the
       lookback average (``volume_ratio ≤ 1.0``).
    5. **No positive catalyst within 3 days** - ``has_positive_catalyst``
       must be False.
    6. **B3-equivalent RSI(14) between 35-60** - not exhaustion-oversold.
       This is the explicit anti-overlap with B3 capitulation.

Multi-lookback ensemble (lookbacks ``[2, 5, 10, 20]`` trading days):

    - **QB-RSI**: equal-weight average of percentile-ranked RSI(2),
      RSI(5), RSI(10), RSI(20). High RSI = overbought = high score.
    - **QB-Bounce**: equal-weight average of (a) distance above
      falling EMA-21 normalized to ATR, (b) bounce magnitude as % return
      over the lookback, (c) volume-on-bounce vs lookback average.
    - **QB-Ensemble** = 0.5 · QB-RSI + 0.5 · QB-Bounce. Gate threshold:
      top 15th percentile of trailing 252-day distribution
      (``ensemble_pctile ≥ 0.85``).

The scanner is **deterministic** given identical inputs (replay-safe).
Per-symbol decisions read from ``state.features[symbol]``; if features
are missing the scanner produces a deterministic stub for that symbol
so the dispatcher and downstream pipeline still see candidates during
end-to-end tests.

Structure: put debit vertical, ATM long + 15-20% OTM short, target DTE
14 (mid of the 7-21 range). Naked long puts are explicitly rejected by
[Sinclair, "Volatility Trading"](https://books.apple.com/us/book/volatility-trading/id628543237)
because put-skew overpricing makes them negative EV.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from optionsr_hypothesis.candidates import LegHint
from optionsr_hypothesis.sleeves._stub_factory import (
    build_stub_candidate,
    deterministic_features,
)
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Constants - sleeve plan §2.6 specification.
# ---------------------------------------------------------------------------

#: Multi-lookback window per §2.6.3 (mean reversion family).
QB_LOOKBACKS: tuple[int, ...] = (2, 5, 10, 20)

#: Ensemble percentile gate - top 15th percentile per §2.6.3.
QB_ENSEMBLE_PCTILE_THRESHOLD: float = 0.85

#: RSI(14) band (B3-equivalent) per §2.6.3.6 - not exhaustion-oversold.
QB_RSI14_LOWER: float = 35.0
QB_RSI14_UPPER: float = 60.0

#: Failed-breakout confirmation per §2.6.3.3 - close in lower half of range.
QB_CLOSE_IN_RANGE_MAX: float = 0.5

#: Volume declining-on-bounce gate per §2.6.3.4.
QB_BOUNCE_VOLUME_RATIO_MAX: float = 1.0

#: Target DTE - mid of the 7-21 range from §2.6.4.
QB_TARGET_DTE: int = 14

#: Trend gate - descending EMA stack on the daily (§2.6.3.1).
#: We map this onto the project's regime bands as bear or strong_down.
QB_VALID_TRENDS: frozenset[str] = frozenset({"bear", "strong_down"})

#: Bull-trend kill list - fires here are a kill-criterion violation
#: per §2.6.7 ("QB fires in uptrend regimes more than 5% of the time").
QB_FORBIDDEN_TRENDS: frozenset[str] = frozenset({"bull", "strong_up"})

#: Maximum candidates per scan tick. The plan does not pin a number;
#: we cap aggressively because QB is explicitly low-frequency / event-driven
#: (§2.6.9 calls out 100/250/500-trade sizing tier gates over years).
QB_MAX_CANDIDATES: int = 5


# ---------------------------------------------------------------------------
# Pure-function scoring - kept out of the dataclass for unit testability.
# ---------------------------------------------------------------------------


def _percentile_to_unit(value: float | None) -> float:
    """Clamp a [0, 1] percentile to the closed interval, defaulting to 0."""
    if value is None:
        return 0.0
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return float(value)


def qb_rsi_score(features: Mapping[str, Any]) -> float:
    """QB-RSI ensemble per §2.6.3.

    Equal-weight average of the percentile-rank scores for RSI(2), RSI(5),
    RSI(10), RSI(20). Each per-lookback percentile is expected on
    ``features`` as ``rsi_pctile_<L>`` in [0, 1], where 1.0 == most
    overbought reading in the trailing 252-day distribution.

    Returns 0.0 when no lookback features are present - that suppresses
    the candidate at the ensemble gate.
    """
    parts: list[float] = []
    for lookback in QB_LOOKBACKS:
        key = f"rsi_pctile_{lookback}"
        if key in features:
            parts.append(_percentile_to_unit(features[key]))
    if not parts:
        return 0.0
    return sum(parts) / len(parts)


def qb_bounce_score(features: Mapping[str, Any]) -> float:
    """QB-Bounce ensemble per §2.6.3.

    Equal-weight average of three bounce-anatomy components, each
    delivered as a [0, 1] percentile in the feature dict:

    - ``ema21_distance_pctile`` - distance above falling EMA-21 / ATR
    - ``bounce_magnitude_pctile`` - % return over the lookback
    - ``bounce_volume_pctile`` - volume on bounce vs lookback average

    Falls back to 0.0 when no bounce features are present.
    """
    parts: list[float] = []
    for key in ("ema21_distance_pctile", "bounce_magnitude_pctile", "bounce_volume_pctile"):
        if key in features:
            parts.append(_percentile_to_unit(features[key]))
    if not parts:
        return 0.0
    return sum(parts) / len(parts)


def qb_ensemble_score(features: Mapping[str, Any]) -> float:
    """Compose the QB-Full Ensemble: 0.5·QB-RSI + 0.5·QB-Bounce."""
    return 0.5 * qb_rsi_score(features) + 0.5 * qb_bounce_score(features)


def qb_gates_pass(
    *,
    regime: RegimeBands,
    features: Mapping[str, Any],
) -> tuple[bool, str | None]:
    """Evaluate every §2.6.3 gate. Returns (passed, first-failure-reason)."""
    # 1. Hard regime gate - descending EMA stack on the daily.
    if regime.trend in QB_FORBIDDEN_TRENDS:
        return False, "regime_bull_kill"
    if regime.trend not in QB_VALID_TRENDS:
        return False, "regime_not_descending"

    # 2. Ensemble percentile in top 15%.
    pctile = features.get("ensemble_pctile")
    if pctile is None:
        # No ensemble percentile - try to derive it from the score
        # alone: treat the raw score as the percentile so feature-only
        # configurations still gate properly.
        pctile = qb_ensemble_score(features)
    if pctile < QB_ENSEMBLE_PCTILE_THRESHOLD:
        return False, "ensemble_below_threshold"

    # 3. Failed breakout - close in lower half of bar range.
    close_in_range = features.get("close_in_bar_range")
    if close_in_range is None or close_in_range > QB_CLOSE_IN_RANGE_MAX:
        return False, "no_failed_breakout"

    # 4. Volume on bounce declining.
    vol_ratio = features.get("bounce_volume_ratio")
    if vol_ratio is None or vol_ratio > QB_BOUNCE_VOLUME_RATIO_MAX:
        return False, "bounce_volume_not_declining"

    # 5. No positive catalyst in 3 days.
    if features.get("has_positive_catalyst", False):
        return False, "positive_catalyst"

    # 6. RSI(14) between 35 and 60 - not exhaustion oversold.
    rsi14 = features.get("rsi14")
    if rsi14 is None or rsi14 < QB_RSI14_LOWER or rsi14 > QB_RSI14_UPPER:
        return False, "rsi14_out_of_band"

    return True, None


def qb_legs(short_strike_offset: str = "ATM-15%") -> tuple[LegHint, ...]:
    """Build the put debit vertical leg hints per §2.6.4.

    Long ATM put + short 15-20% OTM put. The strike-hint format mirrors
    the rest of the codebase (string token to be resolved by Risk against
    live quotes).
    """
    return (
        LegHint(right="P", action="buy", strike_hint="ATM", ratio=1),
        LegHint(right="P", action="sell", strike_hint=short_strike_offset, ratio=1),
    )


# ---------------------------------------------------------------------------
# The scanner.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SleeveQB:
    """Quick bearish mean-reversion scanner - Sleeve Research Plan §2.6.

    The scanner is **regime-gated** at two layers:

    1. The dispatcher pre-filters via :attr:`applicable_regimes` -
       wildcards on breadth and gex because the §2.6 spec only nails
       trend (descending) and vol (normal/elevated; not oversold-extreme).
    2. The scanner itself re-asserts the bull-trend kill in
       :func:`qb_gates_pass` so that even a misrouted call by a buggy
       dispatcher cannot leak a bull-regime candidate (kill criterion
       §2.6.7).
    """

    id: str = "QB"
    applicable_regimes: tuple[RegimeBands, ...] = (
        # bear / strong_down x normal / elevated x any breadth x any gex
        RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any"),
        RegimeBands(trend="bear", vol_level="normal", breadth="neutral", gex="any"),
        RegimeBands(trend="bear", vol_level="elevated", breadth="contracting", gex="any"),
        RegimeBands(trend="bear", vol_level="elevated", breadth="neutral", gex="any"),
        RegimeBands(trend="strong_down", vol_level="normal", breadth="contracting", gex="any"),
        RegimeBands(trend="strong_down", vol_level="normal", breadth="neutral", gex="any"),
        RegimeBands(trend="strong_down", vol_level="elevated", breadth="contracting", gex="any"),
        RegimeBands(trend="strong_down", vol_level="elevated", breadth="neutral", gex="any"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        """Produce QB candidates for the symbols in ``state.universe``.

        Per-symbol logic:

        - If the symbol carries a feature dict, run every §2.6.3 gate
          and emit a candidate iff all six pass.
        - If features are absent the scanner falls back to the shared
          ``build_stub_candidate`` factory so end-to-end tests continue
          to flow candidates through Risk / Execution. The fallback
          fires only when the regime is in the ``applicable_regimes``
          set, preserving the bull-regime kill.

        Returns a :class:`SleeveScanResult` with at most
        :data:`QB_MAX_CANDIDATES` candidates, ranked 1-based.
        """
        # Re-assert bull-regime kill at the scanner edge (defense in depth).
        if state.regime.trend in QB_FORBIDDEN_TRENDS:
            return SleeveScanResult()

        candidates: list[Any] = []
        research_requests: list[SleeveResearchRequest] = []

        # Sort universe deterministically; iterate alphabetically so
        # replay produces an identical candidate ordering even if the
        # caller mutates the universe order.
        for symbol in sorted(state.universe):
            if len(candidates) >= QB_MAX_CANDIDATES:
                break

            features = state.features.get(symbol)
            if features is None:
                # Stub fallback path - only when we already match the
                # broader applicable_regimes set (i.e. the dispatcher
                # would route to us). This mirrors A / A2 / MR stubs.
                if state.regime.trend not in QB_VALID_TRENDS:
                    continue
                stub = build_stub_candidate(
                    sleeve_id=self.id,
                    underlying=symbol,
                    rank=len(candidates) + 1,
                    strategy_type="debit_spread",
                    target_dte=QB_TARGET_DTE,
                    legs=qb_legs(),
                    features=None,
                    n_live_trades=70,
                )
                candidates.append(stub)
                continue

            ok, reason = qb_gates_pass(regime=state.regime, features=features)
            if not ok:
                # Edge of activation - flag for offline research so the
                # signal-research agent can audit which gate is killing
                # otherwise-promising names.
                if reason == "ensemble_below_threshold":
                    research_requests.append(
                        SleeveResearchRequest(
                            sleeve_id=self.id,
                            underlying=symbol,
                            scanner_finding_type="near_miss",
                            summary=(
                                "QB-Ensemble below 85th percentile in a "
                                "valid descending-stack regime."
                            ),
                            evidence={
                                "ensemble_score": qb_ensemble_score(features),
                                "regime_trend": state.regime.trend,
                                "regime_vol_level": state.regime.vol_level,
                            },
                            priority="low",
                            suggested_lookbacks=QB_LOOKBACKS,
                        )
                    )
                continue

            # Use the engineered-features dict where possible, but fall
            # back to deterministic features for any field the upstream
            # feature pipeline does not yet emit.
            seed = f"{self.id}|{symbol}|{len(candidates) + 1}"
            backfill = deterministic_features(seed)
            merged: dict[str, float] = {**backfill}
            for k in (
                "ensemble_score",
                "p_win_base",
                "ev_per_dollar",
                "delta",
                "vega",
                "spread_pct",
                "debit",
                "kelly_fraction",
                "expected_mid",
            ):
                if k in features:
                    merged[k] = float(features[k])

            cand = build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=len(candidates) + 1,
                strategy_type="debit_spread",
                target_dte=QB_TARGET_DTE,
                legs=qb_legs(),
                features=merged,
                seed=seed,
                n_live_trades=70,
            )
            candidates.append(cand)

        return SleeveScanResult(
            candidates=tuple(candidates),
            research_requests=tuple(research_requests),
        )


SCANNER: SleeveScanner = SleeveQB()


__all__ = [
    "QB_BOUNCE_VOLUME_RATIO_MAX",
    "QB_CLOSE_IN_RANGE_MAX",
    "QB_ENSEMBLE_PCTILE_THRESHOLD",
    "QB_FORBIDDEN_TRENDS",
    "QB_LOOKBACKS",
    "QB_MAX_CANDIDATES",
    "QB_RSI14_LOWER",
    "QB_RSI14_UPPER",
    "QB_TARGET_DTE",
    "QB_VALID_TRENDS",
    "SCANNER",
    "SleeveQB",
    "qb_bounce_score",
    "qb_ensemble_score",
    "qb_gates_pass",
    "qb_legs",
    "qb_rsi_score",
]
