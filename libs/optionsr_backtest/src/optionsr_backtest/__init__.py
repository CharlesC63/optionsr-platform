"""OptionsR Sleeve A backtest engine.

Per-bar pipeline:

    data_loader → signal_engine → decision_engine → ev_gate → position_sizer
                                                                      ↓
                                                              kill_switch
                                                                      ↓
                                                              replay_writer

The seven TOS indicators are imported directly from
:mod:`optionsr_core.indicators`. Sleeve A entry rules and EV gates come
from the 11-doc Phase 1 research package in
``experiments/sleeve_a/``.
"""

from __future__ import annotations

__version__ = "0.0.1"

from optionsr_backtest.backtest import Backtest, BacktestConfig, BacktestResult
from optionsr_backtest.decision_engine import (
    Decision,
    DecisionAction,
    DecisionEngine,
    DecisionPayload,
)
from optionsr_backtest.ev_gate import EVGate, GateConfig, GateEvaluation
from optionsr_backtest.kill_switch import (
    BacktestKillSwitch,
    KillState,
    SleeveState,
)
from optionsr_backtest.position_sizer import (
    KellyTier,
    PositionSizer,
    SizingDecision,
)
from optionsr_backtest.signal_engine import (
    INDICATOR_KEYS,
    IndicatorKey,
    IndicatorState,
    SignalEngine,
    SignalState,
)

__all__ = [
    "INDICATOR_KEYS",
    "Backtest",
    "BacktestConfig",
    "BacktestKillSwitch",
    "BacktestResult",
    "Decision",
    "DecisionAction",
    "DecisionEngine",
    "DecisionPayload",
    "EVGate",
    "GateConfig",
    "GateEvaluation",
    "IndicatorKey",
    "IndicatorState",
    "KellyTier",
    "KillState",
    "PositionSizer",
    "SignalEngine",
    "SignalState",
    "SizingDecision",
    "SleeveState",
]
