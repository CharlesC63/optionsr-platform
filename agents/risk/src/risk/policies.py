"""RiskSettings — pydantic-settings sub-model for the Risk Agent.

Extends :class:`optionsr_agent.config.AgentConfig` with Risk-specific knobs.
All fields can be overridden via environment variables prefixed
``OPTIONSR_RISK_``.

Defaults match Master Plan §2.5 (book-level caps + sizing tiers) and §1.3
(six pre-trade EV gates).

Design decision: every numeric threshold lives here so ``agent.py``,
``kelly_sizing.py``, and ``pre_trade_checks.py`` carry no magic numbers.
This mirrors the pattern set by ``OrchestratorSettings`` in Wave 2.
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# ---------------------------------------------------------------------------
# Rejection reason enum — *machine-readable* gate codes carried on
# ``trade_rejection.gate_failed`` and ``no_trade_logged.gate_failed``. The
# trade_rejection schema constrains ``gate_failed`` to a specific enum, so
# this enum's values must be a subset of that schema enum.  We add a few
# *internal* reasons (BP_INSUFFICIENT, MAX_GROSS_DELTA, etc.) and map them
# to the schema enum at emit time — see ``RejectionReason.to_schema_value``.
# ---------------------------------------------------------------------------


class RejectionReason(str, Enum):
    """Machine-readable rejection codes used internally by the Risk Agent.

    Internal codes group every check the agent runs. ``to_schema_value``
    maps each one to a value accepted by the ``trade_rejection.gate_failed``
    JSON-Schema enum. The mapping is deliberately many-to-one so we can
    record fine-grained reasons in our own Postgres tables while still
    satisfying the wire contract.
    """

    # Six pre-trade EV gates (§1.3 / §18.7) ---------------------------------
    GATE_1_EMA_STACK = "GATE_1_EMA_STACK"
    GATE_2_ENSEMBLE_SCORE = "GATE_2_ENSEMBLE_SCORE"
    GATE_3_TENOR = "GATE_3_TENOR"
    GATE_4_EV = "GATE_4_EV"
    GATE_5_P_WIN_HAIRCUT = "GATE_5_P_WIN_HAIRCUT"
    GATE_6_SPREAD = "GATE_6_SPREAD"

    # Book-level caps (§2.5 / §18.8) ----------------------------------------
    BP_INSUFFICIENT = "BP_INSUFFICIENT"
    CONCENTRATION_LIMIT = "CONCENTRATION_LIMIT"
    PER_NAME_CAP = "PER_NAME_CAP"
    PER_SLEEVE_CAP = "PER_SLEEVE_CAP"
    PER_DAY_RISK_CAP = "PER_DAY_RISK_CAP"
    MAX_GROSS_DELTA = "MAX_GROSS_DELTA"
    MAX_NET_DELTA = "MAX_NET_DELTA"
    MAX_VEGA = "MAX_VEGA"
    SPX_SPY_PAIR = "SPX_SPY_PAIR"
    CORRELATION_LIMIT = "CORRELATION_LIMIT"

    # Operational -----------------------------------------------------------
    CIRCUIT_BREAKER_TRIPPED = "CIRCUIT_BREAKER_TRIPPED"
    OUTSIDE_REGIME_BAND = "OUTSIDE_REGIME_BAND"
    SLEEVE_PAUSED = "SLEEVE_PAUSED"
    SLEEVE_RETIRED = "SLEEVE_RETIRED"
    SLEEVE_NOT_ALLOCATED = "SLEEVE_NOT_ALLOCATED"
    CONTEXT_STALE = "CONTEXT_STALE"
    CONTEXT_STRESSED = "CONTEXT_STRESSED"
    SIZING_ZERO_CONTRACTS = "SIZING_ZERO_CONTRACTS"
    INVALID_CANDIDATE = "INVALID_CANDIDATE"

    def to_schema_value(self) -> str:
        """Map internal code to the ``trade_rejection.gate_failed`` enum.

        The wire schema accepts a fixed set of strings (see
        ``trade_rejection.v1.json``). Internal codes that don't have a
        direct counterpart are bucketed onto the closest cap or "circuit_breaker".
        """
        mapping: dict[str, str] = {
            "GATE_1_EMA_STACK": "gate_1_ema_stack",
            "GATE_2_ENSEMBLE_SCORE": "gate_2_ensemble_score",
            "GATE_3_TENOR": "gate_3_tenor",
            "GATE_4_EV": "gate_4_ev",
            "GATE_5_P_WIN_HAIRCUT": "gate_5_p_win_haircut",
            "GATE_6_SPREAD": "gate_6_spread",
            "BP_INSUFFICIENT": "book_per_day_risk_cap",
            "CONCENTRATION_LIMIT": "book_per_name_cap",
            "PER_NAME_CAP": "book_per_name_cap",
            "PER_SLEEVE_CAP": "book_per_sleeve_cap",
            "PER_DAY_RISK_CAP": "book_per_day_risk_cap",
            "MAX_GROSS_DELTA": "book_per_day_risk_cap",
            "MAX_NET_DELTA": "book_per_day_risk_cap",
            "MAX_VEGA": "book_vega_cap",
            "SPX_SPY_PAIR": "book_per_name_cap",
            "CORRELATION_LIMIT": "book_per_name_cap",
            "CIRCUIT_BREAKER_TRIPPED": "circuit_breaker",
            "OUTSIDE_REGIME_BAND": "regime_mismatch",
            "SLEEVE_PAUSED": "context_stressed",
            "SLEEVE_RETIRED": "context_stressed",
            "SLEEVE_NOT_ALLOCATED": "context_stressed",
            "CONTEXT_STALE": "context_stale",
            "CONTEXT_STRESSED": "context_stressed",
            "SIZING_ZERO_CONTRACTS": "book_per_day_risk_cap",
            "INVALID_CANDIDATE": "context_stressed",
        }
        return mapping[self.value]


class KellyTier(str, Enum):
    """Sizing-tier ladder (§2.5)."""

    research = "research"  # Eighth-Kelly (0.125x)
    validated = "validated"  # Quarter-Kelly (0.25x) — floor
    proven = "proven"  # Half-Kelly (0.50x)
    high_conviction = "high_conviction"  # Three-quarter-Kelly (0.75x)


# Tier → Kelly fraction lookup. Locked by §2.5; full-Kelly is *never*
# authorised, hence absent from this table.
TIER_KELLY_FRACTIONS: dict[str, float] = {
    KellyTier.research.value: 0.125,
    KellyTier.validated.value: 0.25,
    KellyTier.proven.value: 0.50,
    KellyTier.high_conviction.value: 0.75,
}

# Maximum admissible Kelly fraction across any tier (§2.5: full-Kelly never
# authorised). Hard cap applied after every regime scalar adjustment.
MAX_KELLY_FRACTION: float = 0.75


class RiskSettings(BaseSettings):
    """Risk-specific configuration knobs.

    Loaded from environment variables prefixed ``OPTIONSR_RISK_``. All
    defaults are documented and tied to a Master Plan section.

    Attributes:
        kelly_cap: Hard upper bound on Kelly fraction after regime scaling.
            §2.5 forbids full-Kelly; default 0.75 (three-quarter-Kelly).
        bp_utilization_max: Maximum fraction of buying power consumable by
            open + new positions before BP_INSUFFICIENT fires. Default 0.95.
        per_name_cap_pct: Per-underlying concentration cap (§2.5: 5%).
        per_sleeve_cap_pct: Per-sleeve concentration cap (§2.5: 25%).
        per_day_risk_cap_pct: Per-day risk burn cap (§2.5: 2%).
        max_gross_delta_per_aum: Gross delta exposure as a fraction of AUM.
        max_net_delta_per_aum: Net delta exposure as a fraction of AUM.
        max_vega_per_aum: Concurrent vega cap per IV-point (§2.5: 1%).
        spx_spy_pair_factor: SPX positions count as ``factor`` * SPY notional
            for per-name aggregation. Default 10 (≈ ETF multiplier).
        correlation_threshold: Pearson correlation above which two underlyings
            count as the same name for concentration purposes.
        gate_4_ev_min: Minimum EV per $1.00 of debit (Gate 4). §1.3: 0.05.
        gate_2_ensemble_min: Minimum B3-Ensemble composite (Gate 2). §1.3: 10.
        gate_5_haircut_pp: P_win haircut percentage points (Gate 5). §1.3: 0.05.
        gate_6_max_spread_pct: Quote spread cap as fraction of mid (Gate 6).
            §1.3: 0.15.
        regime_death_cross_directional_scalar: Multiplier on Kelly for
            directional engines under death-cross regime (§2.5: 0.25).
        regime_vix_elevated_premium_scalar: Multiplier on Kelly for premium-
            selling engines under VIX>=25 (§2.5: 1.50).
        execution_context_max_age_s: Treat ``context:current`` as stale once
            this many seconds old. §2.8: 60s TTL → reject if missing.
        circuit_redis_key: Redis hash key for circuit breaker state
            (Wave-2 F-D-05).
        consume_batch_size: Outbox drain batch size for Risk inbox.
        starting_aum: Bootstrap AUM until allocation_update arrives.
        sleeve_directional_ids: Sleeve IDs the regime death-cross scalar applies to.
        sleeve_premium_selling_ids: Sleeves the VIX-elevated scalar applies to.
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_RISK_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Sizing -----------------------------------------------------------------
    kelly_cap: float = Field(default=MAX_KELLY_FRACTION, gt=0.0, le=1.0)
    bp_utilization_max: float = Field(default=0.95, gt=0.0, le=1.0)

    # Book-level caps --------------------------------------------------------
    per_name_cap_pct: float = Field(default=0.05, gt=0.0, le=1.0)
    per_sleeve_cap_pct: float = Field(default=0.25, gt=0.0, le=1.0)
    per_day_risk_cap_pct: float = Field(default=0.02, gt=0.0, le=1.0)
    max_gross_delta_per_aum: float = Field(default=0.50, gt=0.0, le=10.0)
    max_net_delta_per_aum: float = Field(default=0.20, gt=0.0, le=10.0)
    max_vega_per_aum: float = Field(default=0.01, gt=0.0, le=1.0)
    spx_spy_pair_factor: float = Field(default=10.0, gt=0.0, le=100.0)
    correlation_threshold: float = Field(default=0.85, ge=0.0, le=1.0)

    # Six pre-trade gates ----------------------------------------------------
    gate_4_ev_min: float = Field(default=0.05, ge=0.0, le=10.0)
    gate_2_ensemble_min: float = Field(default=10.0, ge=0.0, le=1000.0)
    gate_5_haircut_pp: float = Field(default=0.05, ge=0.0, le=1.0)
    gate_6_max_spread_pct: float = Field(default=0.15, ge=0.0, le=1.0)

    # Regime scalars ---------------------------------------------------------
    regime_death_cross_directional_scalar: float = Field(default=0.25, gt=0.0, le=10.0)
    regime_vix_elevated_premium_scalar: float = Field(default=1.50, gt=0.0, le=10.0)

    # Operational ------------------------------------------------------------
    execution_context_max_age_s: int = Field(default=120, gt=0, le=3600)
    circuit_redis_key: str = Field(default="circuit:status")
    consume_batch_size: int = Field(default=50, ge=1, le=1000)
    starting_aum: float = Field(default=10_000.0, gt=0.0)

    # Sleeve classification — for regime scalar selection. These are
    # default classifications based on Master Plan v2; override via env if
    # the sleeve roster grows.
    sleeve_directional_ids: list[str] = Field(default_factory=lambda: ["A", "B3", "D"])
    sleeve_premium_selling_ids: list[str] = Field(default_factory=lambda: ["MR", "QB"])
