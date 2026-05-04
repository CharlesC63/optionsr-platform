"""MonitorSettings — pydantic-settings sub-model for the Monitor Agent.

Extends AgentConfig with Monitor-specific thresholds.  All fields can be
overridden via environment variables prefixed with OPTIONSR_.
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MonitorSettings(BaseSettings):
    """Monitor-specific configuration knobs.

    Attributes:
        heartbeat_staleness_s: Seconds of silence before an agent is flagged
            as stale (§2.7 — 2x expected cadence = 2x10s = 20s minimum).
        decay_window_trades: Number of trades in the rolling decay window for
            CUSUM / Page-Hinkley (default 40 per §2.7 trailing t-test).
        rolling_sharpe_63d_warn: 63-day rolling Sharpe below which decay
            analysis protocol fires (§2.7: < 0.3).
        rolling_sharpe_21d_warn: 21-day rolling Sharpe below which SPRT fires
            (§2.7: < 0).
        sprt_alpha: SPRT Type-I error rate alpha (§2.7: 0.10).
        sprt_beta: SPRT Type-II error rate beta (§2.7: 0.20).
        cusum_threshold_k: CUSUM slack parameter k (half the minimum detectable
            shift in mean P&L, scaled to per-trade returns).
        cusum_threshold_h: CUSUM decision threshold h.
        page_hinkley_delta: Page-Hinkley minimum change magnitude δ.
        page_hinkley_threshold: Page-Hinkley alarm threshold λ.
        velocity_kill_min_annual_pct: Minimum annualized compounding % before
            velocity kill fires (§2.7: 30%).
        velocity_kill_quarters: Consecutive quarters below threshold before
            velocity kill triggers (§2.7: 2).
        concentration_kill_pnl_pct: Max single-sleeve P&L share before
            concentration kill fires (§2.7: 60%).
        concentration_kill_months: Consecutive months above threshold before
            concentration kill triggers (§2.7: 6).
        capacity_kill_slippage_pct: Max ratio of realized/modeled slippage
            before capacity kill fires (§2.7: 150% i.e. > 50% excess).
        capacity_kill_days: Consecutive days above slippage threshold (§2.7: 30).
        reconciliation_interval_s: Seconds between full reconciliation runs
            (§2.7: every 5 minutes = 300s).
        health_report_interval_s: Seconds between agent_health_report publications
            (spec: once per minute = 60s).
        reconciliation_divergence_usd: Dollar threshold for position divergence
            alerts (§2.7: > $1).
        health_rolling_window_h: Rolling window in hours for health record
            retention in Postgres (spec: 24h).
        pagerduty_alert_on_stale: Whether to fire PagerDuty-style log on stale
            agent (production hook — log only in dev).
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    heartbeat_staleness_s: int = Field(
        default=60,
        ge=10,
        description="Seconds of silence before an agent is marked stale",
    )
    decay_window_trades: int = Field(
        default=40,
        ge=10,
        description="Rolling trade window for decay detectors (§2.7 trailing t-test)",
    )
    rolling_sharpe_63d_warn: float = Field(
        default=0.3,
        description="63-day rolling Sharpe threshold → decay analysis protocol",
    )
    rolling_sharpe_21d_warn: float = Field(
        default=0.0,
        description="21-day rolling Sharpe threshold → SPRT",
    )
    sprt_alpha: float = Field(
        default=0.10,
        gt=0,
        lt=1,
        description="SPRT Type-I error alpha",
    )
    sprt_beta: float = Field(
        default=0.20,
        gt=0,
        lt=1,
        description="SPRT Type-II error β",
    )
    cusum_threshold_k: float = Field(
        default=0.5,
        description="CUSUM slack parameter k (half minimum detectable shift)",
    )
    cusum_threshold_h: float = Field(
        default=5.0,
        description="CUSUM decision threshold h",
    )
    page_hinkley_delta: float = Field(
        default=0.1,
        description="Page-Hinkley minimum change magnitude δ",
    )
    page_hinkley_threshold: float = Field(
        default=50.0,
        description="Page-Hinkley alarm threshold λ",
    )
    velocity_kill_min_annual_pct: float = Field(
        default=30.0,
        description="Min annualized compounding % before velocity kill (§2.7)",
    )
    velocity_kill_quarters: int = Field(
        default=2,
        ge=1,
        description="Consecutive quarters below velocity threshold before kill",
    )
    concentration_kill_pnl_pct: float = Field(
        default=60.0,
        description="Max single-sleeve P&L share % before concentration kill (§2.7)",
    )
    concentration_kill_months: int = Field(
        default=6,
        ge=1,
        description="Consecutive months above concentration threshold before kill",
    )
    capacity_kill_slippage_ratio: float = Field(
        default=1.5,
        description="Max realized/modeled slippage ratio before capacity kill (§2.7: 150%)",
    )
    capacity_kill_days: int = Field(
        default=30,
        ge=1,
        description="Consecutive days above slippage ratio before capacity kill",
    )
    reconciliation_interval_s: int = Field(
        default=300,
        ge=60,
        description="Seconds between full reconciliation runs (§2.7: 5 min)",
    )
    health_report_interval_s: int = Field(
        default=60,
        ge=10,
        description="Seconds between agent_health_report publications",
    )
    reconciliation_divergence_usd: float = Field(
        default=1.0,
        description="Dollar divergence threshold for position alerts (§2.7: $1)",
    )
    health_rolling_window_h: int = Field(
        default=24,
        ge=1,
        description="Rolling window in hours for health record retention",
    )
    pagerduty_alert_on_stale: bool = Field(
        default=False,
        description="Fire PagerDuty alert on stale agent (enable in prod)",
    )
    cemetery_moratorium_days: int = Field(
        default=252,
        ge=1,
        description="Trading-day moratorium on signal redeployment after cemetery retirement",
    )
    # §11.3 risk-kill thresholds
    live_dd_kill_pct: float = Field(
        default=20.0,
        gt=0,
        description="Live portfolio drawdown % → halve sizing kill (§11.3)",
    )
    sleeve_dd_kill_pct: float = Field(
        default=30.0,
        gt=0,
        description="Per-sleeve drawdown % → mute sleeve kill (§11.3)",
    )
    regime_accuracy_min_pct: float = Field(
        default=70.0,
        gt=0,
        le=100,
        description="Rolling regime classifier accuracy floor (§11.3)",
    )
    regime_accuracy_window_days: int = Field(
        default=60,
        ge=1,
        description="Rolling window for regime accuracy kill (§11.3)",
    )
    sleeve_sharpe_min: float = Field(
        default=0.3,
        description="Monthly Sharpe threshold for sleeve-Sharpe kill (§11.3)",
    )
    sleeve_sharpe_consecutive_months: int = Field(
        default=3,
        ge=1,
        description="Consecutive bad months before sleeve-Sharpe kill fires (§11.3)",
    )
    decay_per_sleeve_overrides: dict[str, dict[str, float]] = Field(
        default_factory=dict,
        description=(
            "Per-sleeve overrides for decay detector thresholds. "
            "Keyed by sleeve_id. Values are dicts with any of: "
            "cusum_h, cusum_k, ph_threshold, ph_delta, sprt_alpha, sprt_beta."
        ),
    )


def resolve_decay_thresholds(settings: MonitorSettings, sleeve_id: str | None) -> dict[str, float]:
    """Resolve effective decay-detector thresholds for a sleeve.

    Falls back to the global MonitorSettings defaults when the sleeve has
    no overrides registered.

    Args:
        settings: MonitorSettings instance.
        sleeve_id: Sleeve identifier (None falls through to defaults).

    Returns:
        Dict with keys cusum_h, cusum_k, ph_threshold, ph_delta,
        sprt_alpha, sprt_beta.
    """
    overrides: dict[str, float] = {}
    if sleeve_id is not None:
        overrides = settings.decay_per_sleeve_overrides.get(sleeve_id, {})
    return {
        "cusum_h": float(overrides.get("cusum_h", settings.cusum_threshold_h)),
        "cusum_k": float(overrides.get("cusum_k", settings.cusum_threshold_k)),
        "ph_threshold": float(overrides.get("ph_threshold", settings.page_hinkley_threshold)),
        "ph_delta": float(overrides.get("ph_delta", settings.page_hinkley_delta)),
        "sprt_alpha": float(overrides.get("sprt_alpha", settings.sprt_alpha)),
        "sprt_beta": float(overrides.get("sprt_beta", settings.sprt_beta)),
    }
