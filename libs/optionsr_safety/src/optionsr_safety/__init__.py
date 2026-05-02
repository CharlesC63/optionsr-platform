"""OptionsR safety library: kill switch, daily halt, caps, shadow logger."""

__version__ = "0.0.1"

from optionsr_safety.daily_halt import DailyHalt, DailyHaltDecision
from optionsr_safety.kill_switch import KillSwitch, KillSwitchResult
from optionsr_safety.lifespan import parity_gated_startup
from optionsr_safety.parity_gate import (
    Gate as ParityGate,
)
from optionsr_safety.parity_gate import (
    GateDecision as ParityGateDecision,
)
from optionsr_safety.parity_gate import (
    ParityGateError,
    RunMode,
    enforce_parity_gate_or_die,
    resolve_run_mode,
)
from optionsr_safety.position_caps import PositionCaps, PositionCheck
from optionsr_safety.shadow_logger import ShadowLogger, ShadowRecord

__all__ = [
    "DailyHalt",
    "DailyHaltDecision",
    "KillSwitch",
    "KillSwitchResult",
    "ParityGate",
    "ParityGateDecision",
    "ParityGateError",
    "PositionCaps",
    "PositionCheck",
    "RunMode",
    "ShadowLogger",
    "ShadowRecord",
    "enforce_parity_gate_or_die",
    "parity_gated_startup",
    "resolve_run_mode",
]
