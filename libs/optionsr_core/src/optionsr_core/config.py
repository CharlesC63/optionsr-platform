"""Pydantic config schemas — sleeve, sizing, EV gates.

The sleeve YAML schema lives in :mod:`configs.sleeves.schema`. This module
defines the runtime config for the agents and shared services.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class SizingCaps(BaseModel):
    """Hard sizing caps. These are floors, not targets — never raise without
    a corresponding ``MASTER_LOG.md`` reversal entry.
    """

    per_name_usd: float = Field(default=300.0, ge=0)
    per_sleeve_pct: float = Field(default=0.25, ge=0, le=1.0)
    per_day_pct: float = Field(default=0.02, ge=0, le=1.0)
    per_iv_vega_pct: float = Field(default=0.01, ge=0, le=1.0)


class EVGates(BaseModel):
    """The six SIG-discipline EV gates."""

    require_positive_ev: bool = True
    require_positive_haircut_ev: bool = True
    haircut_factor: float = Field(default=0.5, gt=0, le=1.0)
    require_two_sided_self_quote: bool = True
    min_win_probability: float = Field(default=0.30, ge=0, le=1.0)
    max_loss_per_name_usd: float = Field(default=300.0, ge=0)


class RuntimeConfig(BaseModel):
    """Top-level runtime config consumed by every agent and service."""

    starting_capital_usd: float = Field(default=6000.0, gt=0)
    sizing_caps: SizingCaps = SizingCaps()
    ev_gates: EVGates = EVGates()
    daily_halt_threshold_pct: float = Field(default=0.02, ge=0, le=1.0)
    kill_switch_enabled: bool = True
