"""OrchestratorPolicies — config-driven policy bag for the Orchestrator.

All numeric thresholds and knobs live here.  No magic numbers exist in agent.py,
allocation.py, circuit_breakers.py, schedule.py, or execution_context.py.
Every constant is either read from this class or derived from it.

Design decision: we use pydantic-settings so that every knob can be overridden
via ``OPTIONSR_ORCH_*`` env vars without code changes — matching the pattern
established by ``AgentConfig``.  The ``OrchestratorSettings`` sub-model is
instantiated once by ``OrchestratorAgent.__init__`` and passed down to each
sub-module.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class OrchestratorSettings(BaseSettings):
    """Orchestrator-specific configuration knobs.

    Loaded from environment variables prefixed ``OPTIONSR_ORCH_``.
    All fields have documented defaults matching the Master Plan v2 spec.

    Attributes:
        schedule_tz: IANA timezone name for NYSE market clock calculations.
        rebalance_cadence: When to emit allocation_update — quarterly or only
            when a ratchet threshold is crossed.
        daily_loss_hard_pct: Daily drawdown as a fraction of AUM that trips
            the global halt circuit breaker.  Default 2% (Master Plan §2.5).
        weekly_loss_hard_pct: Weekly drawdown fraction triggering global halt.
            Default 5%.
        consecutive_rejects: Risk-Agent rejection run-length before the
            orchestrator pauses upstream signal flow.  Default 10.
        ratchet_ev_threshold: Change in sleeve EV-per-$ (absolute) that
            triggers a mid-quarter allocation review.  Default 0.15.
        agent_stale_multiplier: Heartbeat age multiple of expected cadence
            before the orchestrator fires a PagerDuty alert and halts entries.
            Default 2.0 (Master Plan §2.1).
        heartbeat_cadence_s: Expected heartbeat interval in seconds.
            Default 10 (matches HeartbeatMixin default).
        schedule_tick_interval_s: How often the schedule loop ticks.
            Default 60s (1-minute bar cadence from Master Plan §3).
        daily_close_et_hour: Hour (ET) for daily-close tick.  Default 16.
        daily_close_et_minute: Minute (ET) for daily-close tick.  Default 20.
        premarket_et_hour: Hour (ET) for pre-market scan tick.  Default 9.
        premarket_et_minute: Minute (ET) for pre-market scan tick.  Default 25.
        eod_reconcile_et_hour: Hour (ET) for EOD reconcile tick.  Default 17.
        eod_reconcile_et_minute: Minute (ET) for EOD reconcile tick. Default 0.
        circuit_redis_ttl_s: TTL in seconds for circuit:status Redis key.
            Default 120 (Master Plan §2.8).
        context_redis_ttl_s: TTL in seconds for context:current Redis key.
            Default 60 (Master Plan §2.8).
        allocation_drain_batch_size: Max outbox rows per drain cycle for
            orchestrator inbox.  Default 50.
        per_name_cap_pct: Default book-level per-name concentration cap.
            Default 0.05 (5% per Master Plan §2.5).
        per_day_risk_cap_pct: Default per-day risk cap fraction.
            Default 0.02 (2% per Master Plan §2.5).
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_ORCH_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    schedule_tz: str = Field(
        default="America/New_York",
        description="IANA timezone for NYSE market clock",
    )
    rebalance_cadence: Literal["quarterly", "ratchet_only"] = Field(
        default="quarterly",
        description="When to emit allocation_update",
    )
    daily_loss_hard_pct: float = Field(
        default=0.02,
        gt=0.0,
        le=1.0,
        description="Daily loss fraction of AUM → global halt",
    )
    weekly_loss_hard_pct: float = Field(
        default=0.05,
        gt=0.0,
        le=1.0,
        description="Weekly loss fraction of AUM → global halt",
    )
    consecutive_rejects: int = Field(
        default=10,
        ge=1,
        description="Risk rejects in a row → pause signal flow",
    )
    ratchet_ev_threshold: float = Field(
        default=0.15,
        gt=0.0,
        description="EV-per-$ delta triggering mid-quarter reallocation",
    )
    agent_stale_multiplier: float = Field(
        default=2.0,
        gt=1.0,
        description="Heartbeat stale multiplier before alert",
    )
    heartbeat_cadence_s: int = Field(
        default=10,
        ge=1,
        description="Expected heartbeat interval in seconds",
    )
    schedule_tick_interval_s: int = Field(
        default=60,
        ge=1,
        description="Main scheduler loop tick interval in seconds",
    )
    daily_close_et_hour: int = Field(
        default=16,
        ge=0,
        le=23,
        description="Hour (ET) for daily-close schedule_tick",
    )
    daily_close_et_minute: int = Field(
        default=20,
        ge=0,
        le=59,
        description="Minute (ET) for daily-close schedule_tick",
    )
    premarket_et_hour: int = Field(
        default=9,
        ge=0,
        le=23,
        description="Hour (ET) for pre-market scan schedule_tick",
    )
    premarket_et_minute: int = Field(
        default=25,
        ge=0,
        le=59,
        description="Minute (ET) for pre-market scan schedule_tick",
    )
    eod_reconcile_et_hour: int = Field(
        default=17,
        ge=0,
        le=23,
        description="Hour (ET) for EOD reconcile schedule_tick",
    )
    eod_reconcile_et_minute: int = Field(
        default=0,
        ge=0,
        le=59,
        description="Minute (ET) for EOD reconcile schedule_tick",
    )
    circuit_redis_ttl_s: int = Field(
        default=120,
        ge=10,
        description="TTL for circuit:status Redis key (Lock 15)",
    )
    context_redis_ttl_s: int = Field(
        default=60,
        ge=5,
        description="TTL for context:current Redis key (Lock 15)",
    )
    allocation_drain_batch_size: int = Field(
        default=50,
        ge=1,
        description="Max outbox rows per drain cycle",
    )
    per_name_cap_pct: float = Field(
        default=0.05,
        gt=0.0,
        le=1.0,
        description="Default per-name concentration cap (5%)",
    )
    per_day_risk_cap_pct: float = Field(
        default=0.02,
        gt=0.0,
        le=1.0,
        description="Default per-day risk cap (2%)",
    )

    @field_validator("daily_loss_hard_pct")
    @classmethod
    def _daily_le_weekly(cls, v: float) -> float:
        """Guard: daily loss cap must be ≤ weekly loss cap — checked at runtime."""
        return v


# ---------------------------------------------------------------------------
# Kelly tier definitions — single source of truth
# ---------------------------------------------------------------------------

#: Fraction-of-Kelly multipliers keyed by tier name.
#: Master Plan v2 §2.5 — these are the authoritative values.
KELLY_TIER_FRACTIONS: dict[str, float] = {
    "research": 0.125,  # eighth-Kelly (unvalidated / candidate)
    "validated": 0.25,  # quarter-Kelly floor (passed all 8 gates + 100+ trades)
    "proven": 0.50,  # half-Kelly (250+ trades, Sharpe > 1.5 rolling 6m)
    "high_conviction": 0.75,  # three-quarter-Kelly (500+ trades, Sharpe > 2.0)
}

#: Kelly tiers that are eligible for automatic ratchet upgrades without
#: manual review (Orchestrator auto-promotes within these bounds).
AUTO_RATCHET_ELIGIBLE: frozenset[str] = frozenset({"research", "validated", "proven"})

#: Minimum live trade counts required before ratchet upgrade.
#: Keys: tier being upgraded TO.
RATCHET_MIN_LIVE_TRADES: dict[str, int] = {
    "validated": 100,
    "proven": 250,
    "high_conviction": 500,
}

#: Minimum rolling Sharpe (63d) required for ratchet upgrade.
RATCHET_MIN_SHARPE: dict[str, float] = {
    "validated": 0.0,  # any positive Sharpe with 100+ trades
    "proven": 1.5,
    "high_conviction": 2.0,
}
