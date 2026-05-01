"""OptionsR safety library: kill switch, daily halt, caps, shadow logger."""

__version__ = "0.0.1"

from optionsr_safety.daily_halt import DailyHalt, DailyHaltDecision
from optionsr_safety.kill_switch import KillSwitch, KillSwitchResult
from optionsr_safety.position_caps import PositionCaps, PositionCheck
from optionsr_safety.shadow_logger import ShadowLogger, ShadowRecord

__all__ = [
    "DailyHalt",
    "DailyHaltDecision",
    "KillSwitch",
    "KillSwitchResult",
    "PositionCaps",
    "PositionCheck",
    "ShadowLogger",
    "ShadowRecord",
]
