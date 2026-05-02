"""Event-driven backtest engine. Phase 1 implementation."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class BacktestConfig:
    """Top-level backtest config."""

    starting_capital_usd: float
    bars: pd.DataFrame
    fee_per_contract: float = 0.65
    slippage_pct: float = 0.0


@dataclass(frozen=True)
class BacktestResult:
    """Backtest output."""

    equity_curve: pd.Series
    trades: pd.DataFrame
    summary: dict[str, float]


def run_backtest(config: BacktestConfig) -> BacktestResult:
    """Run a single-strategy backtest. Phase 1 implementation."""
    raise NotImplementedError("run_backtest — Phase 1")
