"""OptionsR indicator implementations.

The 7 ThinkOrSwim indicators reimplemented in vectorized pandas.
Source-of-truth math lives in ``charles_tos_indicators_source.md``.
"""

from optionsr_core.indicators._base import Indicator, IndicatorResult
from optionsr_core.indicators.hi_lo_pro import HiLoPro
from optionsr_core.indicators.momentum_continuation import MomentumContinuation
from optionsr_core.indicators.quant_pivots import QuantPivots
from optionsr_core.indicators.ready_aim_fire import ReadyAimFire
from optionsr_core.indicators.reversal_signals import ReversalSignals
from optionsr_core.indicators.squeeze_ultra import SqueezeUltra
from optionsr_core.indicators.ten_x_bars import TenXBars

__all__ = [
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
