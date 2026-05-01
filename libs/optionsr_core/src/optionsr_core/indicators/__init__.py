"""OptionsR indicator implementations.

The 7 ThinkOrSwim indicators reimplemented in vectorized pandas, plus the
new B3-Ensemble (capitulation) and EMA Fibonacci Stack indicators added
in Phase 1.1. Source-of-truth math lives in ``charles_tos_indicators_source.md``
for the original 7 and in ``optionsr_logs/research/sleeve_B3_ensemble_design.md``
for the B3-Ensemble.
"""

from optionsr_core.indicators._base import Indicator, IndicatorResult
from optionsr_core.indicators.b3_ensemble import (
    DEFAULT_ENSEMBLE_THRESHOLD,
    DEFAULT_IV_RANK_CEILING,
    DEFAULT_SECTOR_BREADTH_FLOOR,
    B3Ensemble,
    B3Score,
)
from optionsr_core.indicators.b3_ensemble import (
    DEFAULT_LOOKBACKS as B3_DEFAULT_LOOKBACKS,
)
from optionsr_core.indicators.ema_fib_stack import (
    FIB_LOOKBACKS,
    EmaFibStack,
    FibStack,
)
from optionsr_core.indicators.hi_lo_pro import HiLoPro
from optionsr_core.indicators.momentum_continuation import MomentumContinuation
from optionsr_core.indicators.quant_pivots import QuantPivots
from optionsr_core.indicators.ready_aim_fire import ReadyAimFire
from optionsr_core.indicators.reversal_signals import ReversalSignals
from optionsr_core.indicators.squeeze_ultra import SqueezeUltra
from optionsr_core.indicators.ten_x_bars import TenXBars

__all__ = [
    "B3Ensemble",
    "B3Score",
    "B3_DEFAULT_LOOKBACKS",
    "DEFAULT_ENSEMBLE_THRESHOLD",
    "DEFAULT_IV_RANK_CEILING",
    "DEFAULT_SECTOR_BREADTH_FLOOR",
    "EmaFibStack",
    "FIB_LOOKBACKS",
    "FibStack",
    "HiLoPro",
    "Indicator",
    "IndicatorResult",
    "MomentumContinuation",
    "QuantPivots",
    "ReadyAimFire",
    "ReversalSignals",
    "SqueezeUltra",
    "TenXBars",
]
