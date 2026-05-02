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

from pydantic import Field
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
