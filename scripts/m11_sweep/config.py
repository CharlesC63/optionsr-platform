"""Sleeve A SPY canary configuration (trigger-only).

Per locked design docs experiments/sleeve_a/000-010. Anything you change here
invalidates the golden fixture — bump SLEEVE_A_VERSION accordingly.
"""
from __future__ import annotations
import hashlib
import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import List, Tuple

SLEEVE_A_VERSION = "spy_canary_v1"

REPO_ROOT = Path(os.path.expanduser("~/Documents/GitHub/optionsr-platform"))
DATA_ROOT = Path(os.path.expanduser("~/optionsr-data"))
CHAINS_ROOT = DATA_ROOT / "theta" / "chains_eod"
INTRADAY_5M_ROOT = DATA_ROOT / "massive" / "stocks_intraday_5min"
REPLAY_ROOT = DATA_ROOT / "m11_sweep" / "replays" / SLEEVE_A_VERSION
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "sleeve_a_baseline_v1.json"
REPORT_PATH = REPO_ROOT / "experiments" / "sleeve_a" / "results" / "spy_canary_v1.md"


@dataclass(frozen=True)
class SleeveAParams:
    universe: Tuple[str, ...] = ("SPY",)
    start: str = "2018-01-02"
    end: str = "2025-12-31"

    # signal stack (locked design)
    emas: Tuple[int, ...] = (8, 13, 21, 34, 55, 89)
    min_indicator_confluence: int = 4  # 4-of-6 TOS confluence
    lookbacks: Tuple[int, ...] = (10, 20, 60, 120, 252)

    # options structure
    dte_min: int = 30
    dte_max: int = 90
    long_call_delta_min: float = 0.55
    long_call_delta_max: float = 0.75
    vert_long_delta: float = 0.50
    vert_short_delta: float = 0.30
    iv_pctile_threshold: float = 0.60  # above => prefer debit vertical

    # risk + sizing
    ev_haircut: float = 0.50
    kelly_fraction: float = 0.125  # eighth-Kelly
    per_name_cap_usd: float = 300.0
    daily_risk_cap_usd: float = 120.0

    # mode
    scale_in: bool = False  # trigger-only
    sleeve_id: str = "A"
    sleeve_version: str = SLEEVE_A_VERSION


@dataclass(frozen=True)
class WalkForwardParams:
    train_months: int = 24
    test_months: int = 6
    step_months: int = 3
    embargo_days: int = 5
    sr_threshold: float = 0.8
    maxdd_threshold: float = 0.25
    min_trades: int = 10


@dataclass(frozen=True)
class CPCVParams:
    n_groups: int = 10
    n_test_groups: int = 2
    embargo_pct: float = 0.01


@dataclass(frozen=True)
class PBOParams:
    n_splits: int = 16  # CSCV S=16


@dataclass(frozen=True)
class EightGateParams:
    sr_min: float = 1.0
    maxdd_max: float = 0.20
    min_trades: int = 100


@dataclass(frozen=True)
class CanaryConfig:
    sleeve: SleeveAParams = field(default_factory=SleeveAParams)
    wf: WalkForwardParams = field(default_factory=WalkForwardParams)
    cpcv: CPCVParams = field(default_factory=CPCVParams)
    pbo: PBOParams = field(default_factory=PBOParams)
    eight_gate: EightGateParams = field(default_factory=EightGateParams)

    def to_dict(self) -> dict:
        def _conv(v):
            if hasattr(v, "__dataclass_fields__"):
                return {k: _conv(getattr(v, k)) for k in v.__dataclass_fields__}
            if isinstance(v, tuple):
                return list(v)
            return v
        return _conv(self)

    def hash(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True).encode()
        return hashlib.sha256(payload).hexdigest()[:16]


def smoke_config() -> CanaryConfig:
    """1-year smoke (SPY 2024) for plumbing validation."""
    base = CanaryConfig()
    base = CanaryConfig(
        sleeve=SleeveAParams(
            **{**asdict(base.sleeve), "start": "2024-01-02", "end": "2024-12-31"}
        ),
        wf=base.wf,
        cpcv=base.cpcv,
        pbo=base.pbo,
        eight_gate=base.eight_gate,
    )
    return base

def intraday_5m_smoke_config() -> CanaryConfig:
    """M11.4-intraday: SPY 5-min Q1 2024 (only intraday data we have).

    Plumbing + signal-density check on indicators' design timeframe.
    """
    base = CanaryConfig()
    base = CanaryConfig(
        sleeve=SleeveAParams(
            **{**asdict(base.sleeve), "start": "2024-01-02", "end": "2024-04-03"}
        ),
        wf=base.wf,
        cpcv=base.cpcv,
        pbo=base.pbo,
        eight_gate=base.eight_gate,
    )
    return base
