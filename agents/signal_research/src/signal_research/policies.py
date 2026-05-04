"""SignalResearchSettings — pydantic-settings sub-model for the Signal Research Agent.

Extends :class:`optionsr_agent.config.AgentConfig` with research-specific
knobs.  All fields can be overridden via environment variables prefixed
``OPTIONSR_SIGNAL_RESEARCH_``.

Defaults match Master Plan v2 §2.4 (research thresholds + Lock 12 tier
ladder).  Lock 12: full-Kelly (1.00x) is never authorised; the highest
admissible tier is TIER_4 / high_conviction = 0.75.

Design decision: every numeric threshold lives here so ``agent.py``,
``findings_persistence.py``, and the harnesses carry no magic numbers.
This mirrors the pattern set by ``RiskSettings`` in Wave 3.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# F-H-05: tier boundary tolerance. Floats arriving from the harness can
# carry ULP-level rounding error (e.g. ``0.55 + 0.0`` returning
# ``0.5499999999999999`` after upstream arithmetic). Without a tolerance,
# a finding sitting *exactly* on a tier floor would non-deterministically
# classify as the lower tier on some platforms / numpy builds. We use the
# same tolerance Wave-3 settled on for fill / NAV comparisons.
_TIER_BOUNDARY_REL_TOL = 1e-9
_TIER_BOUNDARY_ABS_TOL = 1e-12


def _ge(value: float, threshold: float) -> bool:
    """Return ``True`` iff ``value`` is greater than or *isclose to* ``threshold``.

    Wave-4 F-H-05: the tier ladder treats the boundary as inclusive, but
    a strict ``>=`` is brittle under floating-point arithmetic. We treat
    a finding that sits within :data:`_TIER_BOUNDARY_ABS_TOL` of the
    floor as qualifying for the tier.
    """
    if value >= threshold:
        return True
    return math.isclose(
        value,
        threshold,
        rel_tol=_TIER_BOUNDARY_REL_TOL,
        abs_tol=_TIER_BOUNDARY_ABS_TOL,
    )


class ConfidenceTier(str, Enum):
    """Lock 12 confidence tier ladder.

    Each tier corresponds to a Kelly-fraction tier carried into Risk's
    sizer.  The Risk Agent owns the actual sizing arithmetic; Signal
    Research only *recommends* a tier.
    """

    TIER_1 = "TIER_1"  # research / eighth-Kelly (0.125x)
    TIER_2 = "TIER_2"  # validated / quarter-Kelly (0.25x) — promotion floor
    TIER_3 = "TIER_3"  # proven / half-Kelly (0.50x)
    TIER_4 = "TIER_4"  # high_conviction / three-quarter-Kelly (0.75x)


# Tier → Kelly fraction lookup. Locked by §2.5; full-Kelly is *never*
# authorised, hence absent from this table.
TIER_KELLY_FRACTIONS: dict[str, float] = {
    ConfidenceTier.TIER_1.value: 0.125,
    ConfidenceTier.TIER_2.value: 0.25,
    ConfidenceTier.TIER_3.value: 0.50,
    ConfidenceTier.TIER_4.value: 0.75,
}

# Tier → Kelly tier name carried on signal_library_update.kelly_tier
# (so consumers stay decoupled from the TIER_N enum surface).
TIER_TO_KELLY_NAME: dict[str, str] = {
    ConfidenceTier.TIER_1.value: "research",
    ConfidenceTier.TIER_2.value: "validated",
    ConfidenceTier.TIER_3.value: "proven",
    ConfidenceTier.TIER_4.value: "high_conviction",
}

# Maximum admissible Kelly fraction across any tier (§2.5: full-Kelly
# never authorised). The Kelly fraction emitted on a finding is the *raw*
# implied Kelly; Risk applies the tier scalar at sizing time. We still
# refuse to advertise a tier that would exceed this hard ceiling.
MAX_KELLY_FRACTION: float = 0.75


class RecommendedStatus(str, Enum):
    """Lifecycle hint emitted on every finding.

    Hypothesis owns the actual transition; Signal Research is advisory.
    """

    research = "research"
    paper_live = "paper_live"
    live = "live"
    retire = "retire"


class SignalResearchSettings(BaseSettings):
    """Signal Research configuration knobs.

    Loaded from environment variables prefixed ``OPTIONSR_SIGNAL_RESEARCH_``.
    All defaults are documented and tied to a Master Plan section.

    Attributes:
        min_n_trades_for_promotion: Minimum trade count before a finding
            can recommend ``paper_live`` (Lock 12: 30 trades).
        min_n_trades_for_live: Minimum trade count before a finding can
            recommend ``live`` (Lock 12: 100 trades).
        tier_2_sharpe_floor: Sharpe floor for TIER_2 (validated).
        tier_3_sharpe_floor: Sharpe floor for TIER_3 (proven).
        tier_4_sharpe_floor: Sharpe floor for TIER_4 (high_conviction).
        tier_2_win_rate_floor: Win rate floor for TIER_2.
        tier_3_win_rate_floor: Win rate floor for TIER_3.
        tier_4_win_rate_floor: Win rate floor for TIER_4.
        retire_max_dd_threshold: Above this drawdown, recommend retire.
        retire_sharpe_threshold: Below this sharpe, recommend retire.
        default_lookback_days: Default harness lookback when the upstream
            request omits ``suggested_lookbacks``.
        consume_batch_size: Outbox drain batch size for Signal Research's
            inbox.
        kelly_cap: Hard upper bound on the implied Kelly fraction
            advertised in a finding (§2.5: 0.75).
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_SIGNAL_RESEARCH_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Promotion gates (Lock 12) ----------------------------------------------
    min_n_trades_for_promotion: int = Field(default=30, ge=1)
    min_n_trades_for_live: int = Field(default=100, ge=1)

    # Tier ladder thresholds. Defaults are conservative and match the
    # quant board's Lock 12 v2 vote (TIER_4 requires ≥1.5 sharpe and ≥60%
    # win rate, TIER_2 requires ≥0.7 and ≥45%).
    tier_2_sharpe_floor: float = Field(default=0.7, ge=0.0, le=10.0)
    tier_3_sharpe_floor: float = Field(default=1.1, ge=0.0, le=10.0)
    tier_4_sharpe_floor: float = Field(default=1.5, ge=0.0, le=10.0)
    tier_2_win_rate_floor: float = Field(default=0.45, ge=0.0, le=1.0)
    tier_3_win_rate_floor: float = Field(default=0.52, ge=0.0, le=1.0)
    tier_4_win_rate_floor: float = Field(default=0.60, ge=0.0, le=1.0)

    # Retire heuristics ------------------------------------------------------
    retire_max_dd_threshold: float = Field(default=0.40, ge=0.0, le=1.0)
    retire_sharpe_threshold: float = Field(default=-0.20, ge=-10.0, le=10.0)

    # Harness knobs ----------------------------------------------------------
    default_lookback_days: int = Field(default=252, ge=1, le=2520)

    # Operational ------------------------------------------------------------
    consume_batch_size: int = Field(default=50, ge=1, le=1000)
    kelly_cap: float = Field(default=MAX_KELLY_FRACTION, gt=0.0, le=1.0)


def classify_tier(
    *,
    sharpe: float,
    win_rate: float,
    n_trades: int,
    settings: SignalResearchSettings,
) -> ConfidenceTier:
    """Map a finding's metrics onto the Lock-12 confidence tier ladder.

    The ladder is intersection-based: a candidate must satisfy *both* the
    Sharpe floor and the win-rate floor for a tier to be awarded.  Below
    the TIER_2 floors the result is TIER_1 ("research-only").

    Args:
        sharpe: Annualised Sharpe ratio.
        win_rate: Empirical win rate, in [0, 1].
        n_trades: Number of trades in the harness sample.
        settings: Active :class:`SignalResearchSettings`.

    Returns:
        The highest tier the finding qualifies for.
    """
    # n_trades is a *promotion* gate, not a tier gate: a high-Sharpe sample
    # with too few trades still earns a TIER but cannot graduate beyond
    # ``research`` recommended_status (handled in :func:`recommend_status`).
    del n_trades

    if _ge(sharpe, settings.tier_4_sharpe_floor) and _ge(win_rate, settings.tier_4_win_rate_floor):
        return ConfidenceTier.TIER_4
    if _ge(sharpe, settings.tier_3_sharpe_floor) and _ge(win_rate, settings.tier_3_win_rate_floor):
        return ConfidenceTier.TIER_3
    if _ge(sharpe, settings.tier_2_sharpe_floor) and _ge(win_rate, settings.tier_2_win_rate_floor):
        return ConfidenceTier.TIER_2
    return ConfidenceTier.TIER_1


def recommend_status(
    *,
    tier: ConfidenceTier,
    sharpe: float,
    max_dd: float,
    n_trades: int,
    settings: SignalResearchSettings,
) -> RecommendedStatus:
    """Map metrics → ``recommended_status`` (Lock 12 lifecycle hint).

    Decision tree:
    1. If sharpe is catastrophic OR drawdown above retire threshold → ``retire``.
    2. If tier is TIER_1 (below validated floor) → ``research``.
    3. If sample size is below ``min_n_trades_for_promotion`` → ``research``.
    4. If sample size is below ``min_n_trades_for_live`` → ``paper_live``.
    5. Otherwise → ``live``.

    Args:
        tier: Result of :func:`classify_tier`.
        sharpe: Annualised Sharpe ratio.
        max_dd: Maximum drawdown as a positive fraction of equity.
        n_trades: Number of trades in the harness sample.
        settings: Active :class:`SignalResearchSettings`.

    Returns:
        Recommended lifecycle status.
    """
    if sharpe <= settings.retire_sharpe_threshold or max_dd >= settings.retire_max_dd_threshold:
        return RecommendedStatus.retire
    if tier is ConfidenceTier.TIER_1:
        return RecommendedStatus.research
    if n_trades < settings.min_n_trades_for_promotion:
        return RecommendedStatus.research
    if n_trades < settings.min_n_trades_for_live:
        return RecommendedStatus.paper_live
    return RecommendedStatus.live


# ---------------------------------------------------------------------------
# UW (Unusual Whales) filter-enforcement policy
# ---------------------------------------------------------------------------
#
# Master Plan v2 §C and §8 Phase 4 DoD: "Charts generate trades. UW filters
# them. Never reverse."  Unusual Whales is a *post-candidate filter* — it
# vetoes or annotates candidates produced by primary chart/microstructure
# signal generators. Treating UW as a primary generator inverts the data
# flow (UW data is sparse, latency-bound, and not coverage-complete enough
# to seed candidates) and is therefore disallowed at the config layer.
#
# The :func:`validate_signal_config` helper is the single chokepoint where
# the policy is enforced.  It raises ``pydantic.ValidationError`` whenever
# a config declares Unusual Whales as the primary generator. The
# Hypothesis Agent, the Signal Research Agent, and the future cockpit
# Research Lab all call this validator before persisting any signal
# config.

# Aliases that resolve to "Unusual Whales" — kept lowercase for case-
# insensitive matching.  The set is intentionally small and explicit;
# a typo like ``unusualwhales-flow`` is *not* matched (and that is by
# design — the validator should fail loud, not silently let an unknown
# string through).
_UW_ALIASES: frozenset[str] = frozenset(
    {
        "uw",
        "unusual_whales",
        "unusualwhales",
        "unusual-whales",
        "unusual whales",
    }
)


def _is_uw(name: str | None) -> bool:
    """Return ``True`` if ``name`` refers to Unusual Whales."""
    if not name:
        return False
    return name.strip().lower() in _UW_ALIASES


class SignalConfig(BaseModel):
    """Minimal pydantic model used to validate a signal config payload.

    The contract is small on purpose: production signal YAMLs carry many
    more fields (sizing, risk, instrumentation), but the *only* invariant
    Phase 4 enforces here is the UW-as-filter rule.  All other fields
    pass through via ``model_config = {"extra": "allow"}`` so callers can
    feed in their full YAML without losing data.

    Fields:
        signal_id:           Stable identifier (e.g. ``b3_capitulation_long``).
        primary_generator:   Name of the primary signal generator. Must
                             NOT be a UW alias.
        post_candidate_filters: List of post-candidate filter names. UW
                             is allowed (and expected) here.
    """

    model_config = {"extra": "allow"}

    signal_id: str = Field(min_length=1)
    primary_generator: str = Field(min_length=1)
    post_candidate_filters: list[str] = Field(default_factory=list)

    @field_validator("primary_generator")
    @classmethod
    def _reject_uw_as_primary(cls, value: str) -> str:
        if _is_uw(value):
            raise ValueError(
                "Unusual Whales (UW) is a post-candidate filter per Master "
                "Plan §C; it must not be configured as the primary signal "
                "generator. Move 'UW' to post_candidate_filters and pick a "
                "chart/microstructure generator (e.g. ema_stack, capitulation, "
                "vol_skew) as primary."
            )
        return value


def validate_signal_config(config: dict[str, Any]) -> SignalConfig:
    """Validate a raw signal-config dict; raise ``ValidationError`` on UW-as-primary.

    Args:
        config: Raw config dict (typically loaded from a signal YAML in
                ``signal_library/``).

    Returns:
        A fully-validated :class:`SignalConfig`.

    Raises:
        pydantic.ValidationError: The config violates a constraint —
            most notably, declares UW as ``primary_generator``.
    """
    return SignalConfig.model_validate(config)


def cap_kelly_fraction(raw_kelly: float, settings: SignalResearchSettings) -> float:
    """Clamp a raw implied-Kelly fraction to ``[0.0, settings.kelly_cap]``.

    Master Plan §2.5 forbids advertising a Kelly fraction above the cap
    even on findings; Risk applies its own tier scalar after this.  Values
    below 0 are clamped to 0 (a negative-EV strategy never sizes).

    Args:
        raw_kelly: Implied Kelly fraction from harness arithmetic.
        settings: Active :class:`SignalResearchSettings`.

    Returns:
        Clamped Kelly fraction in [0, kelly_cap].
    """
    if raw_kelly <= 0.0:
        return 0.0
    return min(raw_kelly, settings.kelly_cap)
