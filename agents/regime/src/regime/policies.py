"""RegimeSettings — pydantic-settings policy bag for the Regime Agent.

Extends :class:`optionsr_agent.config.AgentConfig` with regime-specific
tuning knobs. All fields can be overridden via environment variables
prefixed ``OPTIONSR_REGIME_``.

Defaults match Master Plan v2 §2.2, the OptionsR_Sleeve_Research_Plan_v1
§5.2 allocation table, and Lock 12 (Quarter-Kelly capping).

Design decision: every numeric threshold lives here so ``classifiers.py``
and ``agent.py`` carry no magic numbers. Mirrors the pattern set by
``RiskSettings`` and ``OrchestratorSettings``.
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RegimeLabel(str, Enum):
    """High-level four-band regime classification per task spec.

    Boundaries (defaults — overridable via :class:`RegimeSettings`):
        - ``risk_on_low_vol``: VIX < 15, contango term structure, breadth > 1.0
        - ``risk_on_high_vol``: VIX 15-25, breadth > 0.7
        - ``risk_off``: VIX > 25 OR breadth < 0.5
        - ``crisis``: VIX > 40 AND backwardation AND breadth < 0.3
    """

    risk_on_low_vol = "risk_on_low_vol"
    risk_on_high_vol = "risk_on_high_vol"
    risk_off = "risk_off"
    crisis = "crisis"


class SnapshotKind(str, Enum):
    """Cadence kind for a snapshot."""

    daily = "daily"
    intraday = "intraday"
    rth_minute = "rth_minute"
    off_hours_5min = "off_hours_5min"


class TransitionKind(str, Enum):
    """Direction of severity change between two regime labels."""

    escalation = "escalation"
    de_escalation = "de_escalation"
    lateral = "lateral"


class ClassifierKind(str, Enum):
    """Which classifier backend the agent should use."""

    rules = "rules"
    hmm = "hmm"
    ensemble = "ensemble"


# Severity ordering. Higher = more risk-off. Used by the transition
# classifier to label escalation vs. de-escalation flips.
LABEL_SEVERITY: dict[str, int] = {
    RegimeLabel.risk_on_low_vol.value: 0,
    RegimeLabel.risk_on_high_vol.value: 1,
    RegimeLabel.risk_off.value: 2,
    RegimeLabel.crisis.value: 3,
}


class RegimeSettings(BaseSettings):
    """Regime Agent configuration knobs.

    Loaded from environment variables prefixed ``OPTIONSR_REGIME_``. Every
    threshold is documented and tied to its Master Plan / Sleeve Plan
    section. Pure-function classifiers consume an instance of this class
    so unit tests can vary individual thresholds without forking the
    agent.

    Attributes:
        vix_low_max: Upper bound on VIX for ``risk_on_low_vol`` (Master
            Plan §2.2 default 15.0).
        vix_normal_max: Upper bound on VIX for ``risk_on_high_vol``
            (default 25.0; transition to ``risk_off`` above).
        vix_crisis_min: Lower bound on VIX for ``crisis`` (default 40.0).
        breadth_expansion_min: Advance / decline ratio above which breadth
            is considered expanding (default 1.0).
        breadth_neutral_min: Lower bound for "neutral" breadth band
            (default 0.7).
        breadth_contraction_min: Floor below which breadth is "contracting"
            (default 0.5; ``risk_off`` triggers).
        breadth_crisis_max: Upper bound below which breadth is "crisis"
            (default 0.3).
        term_slope_contango_min: VIX front-back slope above which the
            curve is contango. Slope = front - back; positive = contango.
        rv_high_threshold: Annualised realized vol percentile above which
            ``vol_level`` flips from ``normal`` → ``elevated`` (default 0.30).
        rv_extreme_threshold: Threshold for ``vol_level == 'extreme'``
            (default 0.50).
        rth_tick_interval_s: Tick cadence during regular trading hours
            (Master Plan §2.2: 60s).
        off_hours_tick_interval_s: Tick cadence outside RTH (default 300s).
        context_ttl_s: TTL for the Redis ``regime:context:current`` key. Master
            Plan §2.8 says 60s for execution_context_update; the regime
            snapshot TTL is 300s per the task spec to allow tick gap
            tolerance during 60s + jitter cadences.
        crisis_sleeve_multiplier: Multiplier applied to all sleeves under
            ``crisis`` regime (Lock 12: halve all allocations → 0.50).
        crisis_halt_zero_dte: Whether to halt the 0DTE sleeve under
            ``crisis``. Master Plan §2.2: True.
        risk_off_sleeve_reduction_set: Sleeves whose allocation is reduced
            by 25% under ``risk_off`` (default {"A", "A2", "I39"}).
        risk_off_reduction_multiplier: 1.00 - 0.25 = 0.75 default.
        risk_on_low_vol_boost_set: Sleeves boosted by 15% under
            ``risk_on_low_vol`` (default {"MR"}).
        risk_on_low_vol_boost_multiplier: 1.00 + 0.15 = 1.15 default.
        zero_dte_sleeve_id: Identifier for the 0DTE sleeve (default "0DTE").
        spx_intraday_drop_threshold: SPX 1-minute log return below which
            ``regime_override`` is set to ``gap_down_2pct``. Default
            -0.005 (matches Wave-3 Orchestrator stress logic; -0.005
            sustained across an hour is ~3% session drop).
        consume_batch_size: Outbox drain batch size for inbound messages.
        snapshot_dedup_window_s: Window inside which two snapshots with
            the same regime label are deduped at the outbox layer
            (default 30s; matches the 60s tick cadence so a single
            re-emit per minute is the worst case).
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_REGIME_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # VIX bands ------------------------------------------------------
    vix_low_max: float = Field(default=15.0, gt=0.0, le=100.0)
    vix_normal_max: float = Field(default=25.0, gt=0.0, le=100.0)
    vix_crisis_min: float = Field(default=40.0, gt=0.0, le=200.0)

    # Breadth bands -----------------------------------------------
    breadth_expansion_min: float = Field(default=1.0, gt=0.0, le=10.0)
    breadth_neutral_min: float = Field(default=0.7, gt=0.0, le=10.0)
    breadth_contraction_min: float = Field(default=0.5, gt=0.0, le=10.0)
    breadth_crisis_max: float = Field(default=0.3, ge=0.0, le=10.0)

    # Term structure ----------------------------------------------
    term_slope_contango_min: float = Field(default=0.0, gt=-100.0, le=100.0)

    # Realised vol ------------------------------------------------
    rv_high_threshold: float = Field(default=0.30, gt=0.0, le=10.0)
    rv_extreme_threshold: float = Field(default=0.50, gt=0.0, le=10.0)

    # Cadence ------------------------------------------------------
    rth_tick_interval_s: float = Field(default=60.0, gt=0.0, le=3600.0)
    off_hours_tick_interval_s: float = Field(default=300.0, gt=0.0, le=86400.0)
    context_ttl_s: int = Field(default=300, gt=0, le=86400)

    # Allocation overrides (Lock 12) -------------------------------
    crisis_sleeve_multiplier: float = Field(default=0.50, ge=0.0, le=2.0)
    crisis_halt_zero_dte: bool = Field(default=True)
    risk_off_reduction_multiplier: float = Field(default=0.75, ge=0.0, le=2.0)
    risk_on_low_vol_boost_multiplier: float = Field(default=1.15, ge=0.0, le=2.0)
    zero_dte_sleeve_id: str = Field(default="0DTE")
    risk_off_sleeve_reduction_set: list[str] = Field(default_factory=lambda: ["A", "A2", "I39"])
    risk_on_low_vol_boost_set: list[str] = Field(default_factory=lambda: ["MR"])

    # Stress thresholds -------------------------------------------
    spx_intraday_drop_threshold: float = Field(default=-0.005, ge=-1.0, le=0.0)

    # Operational --------------------------------------------------
    consume_batch_size: int = Field(default=50, ge=1, le=1000)
    snapshot_dedup_window_s: int = Field(default=30, ge=1, le=3600)

    # Classifier backend ------------------------------------------
    classifier: ClassifierKind = Field(default=ClassifierKind.rules)
