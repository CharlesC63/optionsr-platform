"""Base classes for the indicator stack.

Every indicator implements ``compute(df)`` returning an :class:`IndicatorResult`.
Vectorized pandas only — no per-row Python loops in production indicator code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

REQUIRED_OHLCV_COLUMNS = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class IndicatorResult:
    """Container for the output of an indicator.

    Attributes:
        name: Human-readable indicator name (e.g. ``"10x Bars"``).
        values: Primary signal series, indexed by bar. Semantics are
            indicator-specific. For example, 10x Bars uses
            ``{1: long_green, -1: short_red, 0: neutral_yellow}``.
        metadata: Auxiliary series and scalars produced by the indicator
            (e.g. ``volume_strength`` for 10x Bars, ``ADX``, ``DI+``, ``DI-``).
            Anything a researcher would want to inspect or feed into a sleeve.
        params: The exact parameter values used to compute the result.
            Recorded so that runs are reproducible from configs.
    """

    name: str
    values: pd.Series
    metadata: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)


class Indicator(ABC):
    """Abstract base class for all indicators.

    Subclasses must implement :meth:`compute`. Subclasses should NOT mutate
    the input DataFrame.
    """

    name: str = "Indicator"

    @abstractmethod
    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        """Compute the indicator on a bar-indexed OHLCV DataFrame.

        Args:
            df: DataFrame with columns ``open``, ``high``, ``low``,
                ``close``, ``volume``. Index must be sorted.

        Returns:
            IndicatorResult with primary values series + metadata.
        """

    @staticmethod
    def _validate_ohlcv(df: pd.DataFrame) -> None:
        """Validate that ``df`` has the required OHLCV columns and is sorted."""
        missing = [c for c in REQUIRED_OHLCV_COLUMNS if c not in df.columns]
        if missing:
            raise ValueError(
                f"DataFrame missing required OHLCV columns: {missing}. "
                f"Got columns: {list(df.columns)}"
            )
        if not df.index.is_monotonic_increasing:
            raise ValueError("DataFrame index must be monotonically increasing.")
