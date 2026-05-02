"""Pure-function regime classifiers.

Every function here takes only its inputs (plus a :class:`RegimeSettings`)
and returns a deterministic decision. No I/O, no side effects, no globals.
This is the layer covered by the bulk of unit tests; the agent (which is
inherently I/O-heavy) is verified end-to-end against mocks.

Design summary (Master Plan v2 §2.2 + Sleeve Plan §5.2):

1. ``classify_vol_level`` — categorical vol band from ``rv_20d`` /
   ``vix_spot``.
2. ``classify_term_structure`` — contango / flat / backwardation from
   the front-back VIX futures slope (front - back).
3. ``classify_breadth`` — expanding / neutral / contracting from the
   advance / decline ratio.
4. ``classify_regime_label`` — composes the four-band high-level label:
   ``risk_on_low_vol`` / ``risk_on_high_vol`` / ``risk_off`` / ``crisis``.
5. ``compute_allocation_overrides`` — Lock 12 multipliers per sleeve.
6. ``compute_intraday_stress`` — boolean stress flag + reason text used
   by Risk and Execution agents.
7. ``compute_sizing_scalar`` — composite Kelly multiplier broadcast on
   the wire (matches the Wave-3 Orchestrator semantics).
8. ``classify_transition`` — escalation / de-escalation / lateral when
   regime label flips.
"""

from __future__ import annotations

from dataclasses import dataclass

from regime.policies import (
    LABEL_SEVERITY,
    RegimeLabel,
    RegimeSettings,
    TransitionKind,
)


@dataclass(frozen=True)
class RegimeFeatures:
    """Frozen feature vector consumed by :func:`classify_regime_label`.

    Optional fields default to ``None`` — the classifier degrades
    gracefully (treating absent inputs as neutral) so a missing data
    feed never crashes the agent. Stress flags can still flip even when
    only VIX is present.
    """

    vix_spot: float | None = None
    vvix_spot: float | None = None
    es_level: float | None = None
    vix_term_slope: float | None = None  # front - back
    breadth_ratio: float | None = None  # advance / decline
    rv_20d: float | None = None
    rv_60d: float | None = None
    spx_1min_return: float | None = None
    news_sentiment: float | None = None  # z-score, optional


# ---------------------------------------------------------------------------
# Component classifiers
# ---------------------------------------------------------------------------


def classify_vol_level(features: RegimeFeatures, settings: RegimeSettings) -> str:
    """Categorise realized vol level.

    Order of preference: ``rv_20d`` → ``vix_spot``. Returns one of
    ``low / normal / elevated / extreme``. Returns ``normal`` when
    neither input is available — this is the safe default so a missing
    feed does not push allocation into the wrong band.

    Args:
        features: Live feature snapshot.
        settings: Regime thresholds.

    Returns:
        One of ``"low"``, ``"normal"``, ``"elevated"``, ``"extreme"``.
    """
    rv = features.rv_20d
    vix = features.vix_spot
    if rv is None and vix is None:
        return "normal"

    # Prefer rv_20d when available
    if rv is not None:
        if rv >= settings.rv_extreme_threshold:
            return "extreme"
        if rv >= settings.rv_high_threshold:
            return "elevated"
        if rv >= settings.rv_high_threshold * 0.5:
            return "normal"
        return "low"

    # Fallback: VIX bands
    assert vix is not None  # for mypy
    if vix >= settings.vix_crisis_min:
        return "extreme"
    if vix >= settings.vix_normal_max:
        return "elevated"
    if vix >= settings.vix_low_max:
        return "normal"
    return "low"


def classify_term_structure(features: RegimeFeatures, settings: RegimeSettings) -> str:
    """Categorise the VIX term structure shape.

    Args:
        features: Live feature snapshot.
        settings: Regime thresholds.

    Returns:
        ``"contango"`` (slope > 0), ``"backwardation"`` (slope < 0),
        ``"flat"`` (|slope| within tolerance), or ``"unknown"`` when the
        slope is unavailable.
    """
    slope = features.vix_term_slope
    if slope is None:
        return "unknown"
    # Tight band around zero counts as flat. Half a percentage point on
    # the slope (0.005 in absolute VIX-vol units) is too tight; we keep
    # the band at the configured threshold magnitude.
    band = abs(settings.term_slope_contango_min) + 0.5
    if slope > settings.term_slope_contango_min + 0.5:
        return "contango"
    if slope < -band:
        return "backwardation"
    return "flat"


def classify_breadth(features: RegimeFeatures, settings: RegimeSettings) -> str:
    """Categorise advance / decline ratio into a breadth band.

    Args:
        features: Live feature snapshot.
        settings: Regime thresholds.

    Returns:
        One of ``"expanding"``, ``"neutral"``, ``"contracting"``,
        ``"unknown"``.
    """
    ratio = features.breadth_ratio
    if ratio is None:
        return "unknown"
    if ratio >= settings.breadth_expansion_min:
        return "expanding"
    if ratio >= settings.breadth_neutral_min:
        return "neutral"
    return "contracting"


# ---------------------------------------------------------------------------
# Composite label
# ---------------------------------------------------------------------------


def classify_regime_label(
    features: RegimeFeatures,
    settings: RegimeSettings,
) -> RegimeLabel:
    """Produce the four-band high-level regime label.

    Decision rubric (mirrors task spec §2 + Sleeve Plan §5.1):

    1. **Crisis** — VIX > ``vix_crisis_min`` AND term structure in
       backwardation AND breadth_ratio < ``breadth_crisis_max``.
       Any single missing input still fires crisis if the others
       unambiguously satisfy it (we keep the rule conservative: all
       three required for a crisis declaration).
    2. **Risk-off** — VIX > ``vix_normal_max`` OR breadth_ratio <
       ``breadth_contraction_min``.
    3. **Risk-on, low vol** — VIX < ``vix_low_max`` AND term structure
       contango AND breadth_ratio > ``breadth_expansion_min``.
    4. **Risk-on, high vol** — fallback (everything that doesn't match
       1-3, primarily VIX in [15, 25] and breadth > 0.7).

    Missing inputs are handled by the helpers above (``classify_vol_level``
    et al.) returning safe defaults.

    Args:
        features: Live feature snapshot.
        settings: Regime thresholds.

    Returns:
        A :class:`RegimeLabel` enum member.
    """
    vix = features.vix_spot
    breadth = features.breadth_ratio
    term = classify_term_structure(features, settings)

    # 1. Crisis (most stringent: AND across all three conditions)
    if (
        vix is not None
        and vix > settings.vix_crisis_min
        and term == "backwardation"
        and breadth is not None
        and breadth < settings.breadth_crisis_max
    ):
        return RegimeLabel.crisis

    # 2. Risk-off (OR across two triggers)
    if (vix is not None and vix > settings.vix_normal_max) or (
        breadth is not None and breadth < settings.breadth_contraction_min
    ):
        return RegimeLabel.risk_off

    # 3. Risk-on low vol (AND across three)
    if (
        vix is not None
        and vix < settings.vix_low_max
        and term == "contango"
        and breadth is not None
        and breadth > settings.breadth_expansion_min
    ):
        return RegimeLabel.risk_on_low_vol

    # 4. Default: risk-on high vol
    return RegimeLabel.risk_on_high_vol


# ---------------------------------------------------------------------------
# Allocation overrides — Lock 12 (Quarter-Kelly capping)
# ---------------------------------------------------------------------------


def compute_allocation_overrides(
    label: RegimeLabel,
    settings: RegimeSettings,
) -> dict[str, float]:
    """Compute the per-sleeve Kelly-multiplier overrides for *label*.

    Lock 12 mandates Quarter-Kelly capping. Per the task spec §3:

    - ``crisis``     → halve all sleeve allocations (multiplier 0.50)
                       and halt 0DTE (multiplier 0.00 on that sleeve).
    - ``risk_off``   → reduce A / A2 / I39 by 25% (multiplier 0.75).
    - ``risk_on_low_vol`` → boost MR (mean reversion) by 15%.
    - ``risk_on_high_vol`` → no overrides; baseline 1.00x everywhere.

    The returned dict only contains entries for sleeves whose multiplier
    differs from the 1.00 baseline. An empty dict therefore means "no
    overrides; downstream agents use their nominal allocations".

    Args:
        label: Current regime label.
        settings: Regime thresholds (sleeve sets + multipliers).

    Returns:
        Dict mapping ``sleeve_id`` to a multiplier in the closed
        interval ``[0.0, 2.0]``.
    """
    overrides: dict[str, float] = {}

    if label is RegimeLabel.crisis:
        # Halve every sleeve we know about. We can't enumerate all
        # sleeves from this layer (Risk owns the full roster), so we
        # broadcast the multiplier with a sentinel key "*" *plus*
        # explicit halve-all entries for the canonical sleeve ids
        # listed in the Sleeve Plan §5.2 column header so consumers
        # that don't honour wildcards still get the right behaviour.
        wildcard_value = settings.crisis_sleeve_multiplier
        overrides["*"] = wildcard_value
        for sid in ("A", "A2", "B1", "B3", "MR", "I39", "I78", "QB", "D"):
            overrides[sid] = wildcard_value
        if settings.crisis_halt_zero_dte:
            overrides[settings.zero_dte_sleeve_id] = 0.0
        return overrides

    if label is RegimeLabel.risk_off:
        for sid in settings.risk_off_sleeve_reduction_set:
            overrides[sid] = settings.risk_off_reduction_multiplier
        return overrides

    if label is RegimeLabel.risk_on_low_vol:
        for sid in settings.risk_on_low_vol_boost_set:
            overrides[sid] = settings.risk_on_low_vol_boost_multiplier
        return overrides

    # risk_on_high_vol — no overrides; baseline 1.00x.
    return overrides


# ---------------------------------------------------------------------------
# Intraday stress + override
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StressDecision:
    """Output of :func:`compute_intraday_stress`.

    Attributes:
        is_stressed: Whether Risk / Execution should reject new fills.
        reason: Human-readable summary, ``None`` when not stressed.
        regime_override: One of ``None / vix_spike / gap_down_2pct /
            circuit_halt / news_halt`` matching
            ``execution_context_update.v1`` enum.
    """

    is_stressed: bool
    reason: str | None
    regime_override: str | None


def compute_intraday_stress(
    features: RegimeFeatures,
    label: RegimeLabel,
    settings: RegimeSettings,
) -> StressDecision:
    """Decide whether the current snapshot is intraday-stressed.

    Logic (mirrors Wave-3 Orchestrator + extended for the four-band
    labels):

    1. Crisis label → always stressed; reason ``"regime=crisis"`` and
       override ``"vix_spike"``.
    2. Risk-off label → stressed; reason ``"regime=risk_off"``.
    3. VIX >= ``vix_normal_max`` → stressed; ``vix_spike``.
    4. SPX 1-min log return < ``spx_intraday_drop_threshold`` →
       stressed; ``gap_down_2pct``.
    5. Otherwise → not stressed.

    Args:
        features: Live feature snapshot.
        label: The classified regime label.
        settings: Regime thresholds.

    Returns:
        :class:`StressDecision`.
    """
    if label is RegimeLabel.crisis:
        return StressDecision(
            is_stressed=True,
            reason="regime=crisis",
            regime_override="vix_spike",
        )

    if label is RegimeLabel.risk_off:
        return StressDecision(
            is_stressed=True,
            reason="regime=risk_off",
            regime_override=None,
        )

    if features.vix_spot is not None and features.vix_spot >= settings.vix_normal_max:
        return StressDecision(
            is_stressed=True,
            reason=f"vix_spot={features.vix_spot:.2f} >= {settings.vix_normal_max:.2f}",
            regime_override="vix_spike",
        )

    if (
        features.spx_1min_return is not None
        and features.spx_1min_return < settings.spx_intraday_drop_threshold
    ):
        return StressDecision(
            is_stressed=True,
            reason=(
                f"spx_1min_return={features.spx_1min_return:.6f} < "
                f"{settings.spx_intraday_drop_threshold:.6f}"
            ),
            regime_override="gap_down_2pct",
        )

    return StressDecision(is_stressed=False, reason=None, regime_override=None)


# ---------------------------------------------------------------------------
# Sizing scalar
# ---------------------------------------------------------------------------


def compute_sizing_scalar(
    label: RegimeLabel,
    features: RegimeFeatures,
    settings: RegimeSettings,
) -> float:
    """Compute the broadcast effective_sizing_scalar for the snapshot.

    The scalar is the conservative (lower) of two well-known modifiers:

    - Crisis → 0.0 (no new capital deployed; reflects "halt" semantics).
    - Risk-off → 0.50 (matches the directional Kelly cut Risk applies on
      ``death_cross``-like environments).
    - VIX >= 25 outside risk-off → 0.25 (matches Wave-3 Orchestrator
      ``death_cross`` scalar on directional sleeves).
    - Otherwise → 1.00.

    Risk Agent applies the per-sleeve scalars (e.g. 1.50 boost on
    premium-selling) on top of this broadcast value; the Regime Agent
    only emits the most conservative composite.

    Args:
        label: Current regime label.
        features: Live feature snapshot.
        settings: Regime thresholds.

    Returns:
        Effective sizing scalar as a float in ``[0.0, 1.0]``.
    """
    if label is RegimeLabel.crisis:
        return 0.0
    if label is RegimeLabel.risk_off:
        return 0.50
    if features.vix_spot is not None and features.vix_spot >= settings.vix_normal_max:
        return 0.25
    return 1.00


# ---------------------------------------------------------------------------
# Transition classifier
# ---------------------------------------------------------------------------


def classify_transition(prior: RegimeLabel | None, new: RegimeLabel) -> TransitionKind:
    """Classify the direction of a regime label flip.

    A ``None`` prior counts as ``lateral`` (cold-start). Same-label
    pairs return ``lateral`` so the caller has a single safe default.

    Args:
        prior: The prior regime label, or ``None`` on cold start.
        new: The new regime label.

    Returns:
        :class:`TransitionKind` enum value.
    """
    if prior is None or prior is new:
        return TransitionKind.lateral
    p = LABEL_SEVERITY[prior.value]
    n = LABEL_SEVERITY[new.value]
    if n > p:
        return TransitionKind.escalation
    if n < p:
        return TransitionKind.de_escalation
    return TransitionKind.lateral
