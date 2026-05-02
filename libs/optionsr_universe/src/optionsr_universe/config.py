"""Typed config loader for spec_target.yaml."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class InclusionCriteria(BaseModel):
    """Universe inclusion criteria — all must be true."""

    market_cap_min_usd: float = Field(..., gt=0)
    price_min_usd: float = Field(..., gt=0)
    avg_daily_share_volume_20d_min: int = Field(..., gt=0)
    avg_daily_options_volume_20d_min: int = Field(..., gt=0)
    has_weekly_options: bool
    bid_ask_spread_atm_monthly_pct_max: float = Field(..., gt=0)


class ExclusionCriteria(BaseModel):
    """Universe exclusion criteria — any one disqualifies."""

    earnings_within_trading_days: int = Field(..., ge=0)
    pending_ma_announcement: bool
    trading_halted: bool
    sec_reporting_delinquent: bool


class UniverseCap(BaseModel):
    """Cap and floor on member count."""

    max_members: int = Field(..., gt=0)
    min_members: int = Field(..., gt=0)
    fallback_market_cap_min_usd: float = Field(..., gt=0)


class RankingRule(BaseModel):
    """How to rank candidates when more than ``max_members`` qualify."""

    primary: str
    tiebreak: str


class MaintenanceRule(BaseModel):
    """Refresh schedule and add/remove grace periods."""

    refresh_schedule: str
    add_grace_period_trading_days: int = Field(..., ge=0)
    remove_grace_period_trading_days: int = Field(..., ge=0)


class DataSourceMap(BaseModel):
    """Which adapter provides each data field."""

    market_cap: str
    share_volume: str
    options_volume: str
    iv: str
    earnings_calendar: str
    ma_news: str


class UniverseConfig(BaseModel):
    """Top-level universe config."""

    universe_id: str
    description: str
    inclusion: InclusionCriteria
    exclusion: ExclusionCriteria
    cap: UniverseCap
    ranking: RankingRule
    maintenance: MaintenanceRule
    data_sources: DataSourceMap


def load_config(path: str | Path) -> UniverseConfig:
    """Load and validate a universe config YAML.

    Args:
        path: Path to YAML file (e.g. ``configs/universe/spec_target.yaml``).

    Returns:
        Validated :class:`UniverseConfig`.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        pydantic.ValidationError: If the YAML fails schema validation.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Universe config not found: {path}")
    with p.open("r") as f:
        raw = yaml.safe_load(f)
    # Strip audit block — not part of the config schema.
    raw.pop("audit", None)
    return UniverseConfig(**raw)
