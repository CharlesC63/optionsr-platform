"""Sleeve YAML schema.

Authoritative Pydantic model for ``configs/sleeves/*.yaml``. Every YAML must
validate against :class:`SleeveConfig`. Any sleeve change starts here.

Locked rules encoded in the schema:

* ``sizing.kelly_tier`` is restricted to the four allowed tiers; ``full``
  is intentionally absent from the enum.
* ``sizing.caps`` mirrors the hard caps in ``optionsr_safety.PositionCaps``.
* ``ensemble.lookbacks`` must contain at least 2 distinct lookbacks; the
  ``optionsr_bt.ensemble.require_ensemble`` helper validates the
  class-specific minimum set at load time.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator


class KellyTier(str, Enum):
    EIGHTH = "eighth"
    QUARTER = "quarter"
    HALF = "half"
    THREE_QUARTER = "three_quarter"


class EnsembleClass(str, Enum):
    TREND = "trend"
    B3_CAPITULATION = "b3_capitulation"
    MEAN_REVERSION = "mean_reversion"


class IndicatorRef(BaseModel):
    """Reference to one of the 7 TOS indicators with parameter overrides."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        ...,
        description="Indicator package name, e.g. 'ten_x_bars', 'squeeze_ultra'.",
    )
    params: dict[str, Any] = Field(default_factory=dict)


class UWFilter(BaseModel):
    """Unusual Whales filter spec. Filters only — never triggers."""

    model_config = ConfigDict(extra="forbid")

    name: str
    params: dict[str, Any] = Field(default_factory=dict)


class EnsembleSpec(BaseModel):
    """Multi-lookback ensemble configuration. Required for any live signal."""

    model_config = ConfigDict(extra="forbid")

    class_: EnsembleClass = Field(..., alias="class")
    lookbacks: list[int] = Field(..., min_length=2)
    agreement_threshold: float = Field(default=0.6, ge=0.0, le=1.0)

    @field_validator("lookbacks")
    @classmethod
    def _unique_and_sorted(cls, v: list[int]) -> list[int]:
        if len(set(v)) != len(v):
            raise ValueError("ensemble lookbacks must be unique")
        if any(x <= 0 for x in v):
            raise ValueError("ensemble lookbacks must be positive")
        return sorted(v)


class SizingCaps(BaseModel):
    """Mirror of ``optionsr_safety.PositionCaps`` defaults — these are floors."""

    model_config = ConfigDict(extra="forbid")

    per_name_usd: float = Field(default=300.0, gt=0)
    per_sleeve_pct: float = Field(default=0.25, gt=0, le=1.0)
    per_day_pct: float = Field(default=0.02, gt=0, le=1.0)
    per_iv_vega_pct: float = Field(default=0.01, gt=0, le=1.0)


class SizingSpec(BaseModel):
    """Sizing config for the sleeve."""

    model_config = ConfigDict(extra="forbid")

    kelly_tier: KellyTier = KellyTier.EIGHTH
    caps: SizingCaps = SizingCaps()
    haircut: float = Field(default=0.5, gt=0, le=1.0)


class StructureSpec(BaseModel):
    """Option structure preferred by the sleeve."""

    model_config = ConfigDict(extra="forbid")

    type: str = Field(
        ...,
        description=(
            "long_call | long_put | call_debit_spread | put_debit_spread | "
            "iron_condor | calendar | diagonal | naked_put"
        ),
    )
    dte_min: int = Field(default=14, ge=0)
    dte_max: int = Field(default=60, ge=1)
    delta_target: float | None = Field(default=None, ge=-1.0, le=1.0)


class ExitSpec(BaseModel):
    """Exit rules."""

    model_config = ConfigDict(extra="forbid")

    profit_target_pct: float = Field(default=0.5, gt=0)
    stop_loss_pct: float = Field(default=0.5, gt=0, le=1.0)
    time_stop_dte: int = Field(default=7, ge=0)


class SleeveConfig(BaseModel):
    """Top-level sleeve configuration."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    sleeve_id: str = Field(..., description="A, B3, A2, MR, 0DTE, etc.")
    sleeve_name: str
    description: str
    enabled: bool = False
    universe: list[str] = Field(default_factory=list)
    indicators: list[IndicatorRef] = Field(default_factory=list)
    uw_filters: list[UWFilter] = Field(default_factory=list)
    ensemble: EnsembleSpec
    sizing: SizingSpec = SizingSpec()
    structure: StructureSpec
    exit: ExitSpec = ExitSpec()


def load_sleeve_yaml(path: str | Path) -> SleeveConfig:
    """Load and validate a sleeve YAML. Raises pydantic.ValidationError on bad config."""
    with Path(path).open() as f:
        raw = yaml.safe_load(f)
    return SleeveConfig.model_validate(raw)
