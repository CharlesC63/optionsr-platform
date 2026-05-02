"""Walk-forward harness runner — bridges BacktestResult to WalkForwardHarness.

The :class:`WalkForwardHarness` is sleeve-agnostic: it only knows how to
score a daily P&L series against the four Lock 4 criteria (Sharpe,
drawdown, n_trades, OOS window length, CPCV-validated upstream).

This module exposes :func:`run_walk_forward_on_backtest`, which:

1. Takes a :class:`BacktestResult` (from optionsr_backtest.Backtest.run)
2. Aggregates trade P&L into a daily P&L series in % of starting NLV
3. Slices the OOS window from the trade timeline
4. Runs the harness and returns a :class:`WalkForwardResult`

Production usage::

    from optionsr_backtest import Backtest, BacktestConfig
    from optionsr_bt.walk_forward_runner import run_walk_forward_on_backtest

    bt = Backtest(BacktestConfig(...))
    result = bt.run(load_request)
    verdict = run_walk_forward_on_backtest(
        result,
        sleeve_id="A",
        oos_start=pd.Timestamp("2026-04-15"),
        oos_end=pd.Timestamp("2026-04-30"),
        cpcv_validated=True,
    )
    if not verdict.passed:
        raise SystemExit(f"Live cutover blocked: {verdict.summary()}")
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import pandas as pd
import structlog

from optionsr_bt.walk_forward_harness import (
    WalkForwardConfig,
    WalkForwardHarness,
    WalkForwardResult,
)

logger = structlog.get_logger(__name__)


class _TradeLike(Protocol):
    """Minimal trade interface the runner relies on.

    optionsr_backtest.TradeRecord satisfies this naturally; tests can
    pass any duck-typed object with these attributes.
    """

    exit_ts: pd.Timestamp
    pnl_dollars: float


class _ResultLike(Protocol):
    """Minimal BacktestResult interface."""

    trades: list[Any]
    starting_capital_usd: float


@dataclass(frozen=True)
class WalkForwardRunnerConfig:
    """Tunable knobs (all default to Lock 4)."""

    harness_config: WalkForwardConfig = field(default_factory=WalkForwardConfig)
    """Underlying harness config; default = Lock 4 thresholds."""

    fail_on_zero_capital: bool = True
    """Raise if starting_capital_usd <= 0 (catches mis-wired backtests)."""


def aggregate_daily_pnl_pct(
    trades: list[Any],
    starting_capital_usd: float,
    oos_start: pd.Timestamp,
    oos_end: pd.Timestamp,
) -> pd.Series:
    """Aggregate per-trade P&L into a daily P&L series in % of starting NLV.

    Args:
        trades: list of TradeRecord-like objects (need ``exit_ts``,
            ``pnl_dollars``).
        starting_capital_usd: NLV at start of OOS — denominator.
        oos_start: First trading day of the OOS window (inclusive).
        oos_end: Last trading day of the OOS window (inclusive).

    Returns:
        A daily P&L Series (% of starting NLV), indexed by trading days
        in [oos_start, oos_end]. Days with no closed trades are 0.0.
    """
    if starting_capital_usd <= 0:
        raise ValueError(f"starting_capital_usd must be > 0, got {starting_capital_usd}")

    # Build daily date range using business-day frequency.
    trading_days = pd.date_range(start=oos_start, end=oos_end, freq="B")
    if trading_days.empty:
        return pd.Series([], dtype=float, name="daily_pnl_pct")

    # Sum trade PnL by exit-day, normalized to %.
    daily_pnl_pct = pd.Series(0.0, index=trading_days, name="daily_pnl_pct")
    for t in trades:
        exit_day = pd.Timestamp(t.exit_ts).normalize()
        if exit_day < trading_days[0] or exit_day > trading_days[-1]:
            continue
        # Snap to nearest trading day (handles weekend exits gracefully).
        idx = trading_days.searchsorted(exit_day)
        if idx >= len(trading_days):
            continue
        snap = trading_days[idx]
        daily_pnl_pct.loc[snap] += float(t.pnl_dollars) / float(starting_capital_usd) * 100.0

    return daily_pnl_pct


def run_walk_forward_on_backtest(
    result: _ResultLike,
    *,
    sleeve_id: str,
    oos_start: pd.Timestamp,
    oos_end: pd.Timestamp,
    cpcv_validated: bool,
    runner_config: WalkForwardRunnerConfig | None = None,
) -> WalkForwardResult:
    """Run the Lock 4 live-cutover gate against a real backtest result.

    Args:
        result: BacktestResult (or duck-typed equivalent).
        sleeve_id: e.g. "A" or "B3".
        oos_start: First trading day of OOS window (inclusive).
        oos_end: Last trading day of OOS window (inclusive).
        cpcv_validated: Whether CPCV was run upstream. False auto-fails
            per Lock 4.
        runner_config: Optional knobs; defaults to Lock 4.

    Returns:
        WalkForwardResult — pass/fail verdict + per-criterion breakdown.

    Raises:
        ValueError: If starting capital is non-positive.
    """
    cfg = runner_config or WalkForwardRunnerConfig()

    if cfg.fail_on_zero_capital and result.starting_capital_usd <= 0:
        raise ValueError(
            "BacktestResult.starting_capital_usd must be > 0 to run "
            f"walk-forward harness; got {result.starting_capital_usd}"
        )

    # Count trades whose exit falls within OOS window.
    oos_trades = [t for t in result.trades if oos_start <= pd.Timestamp(t.exit_ts) <= oos_end]
    n_trades = len(oos_trades)

    daily_pnl = aggregate_daily_pnl_pct(
        result.trades,
        starting_capital_usd=result.starting_capital_usd,
        oos_start=oos_start,
        oos_end=oos_end,
    )

    harness = WalkForwardHarness(cfg.harness_config)
    verdict = harness.run(
        sleeve_id=sleeve_id,
        daily_pnl_pct=daily_pnl,
        n_trades=n_trades,
        oos_start=oos_start,
        oos_end=oos_end,
        cpcv_validated=cpcv_validated,
    )

    logger.info(
        "walk_forward_runner_complete",
        sleeve=sleeve_id,
        n_trades=n_trades,
        passed=verdict.passed,
        sharpe=round(verdict.sharpe_oos, 3),
        max_dd_pct=round(verdict.max_drawdown_oos_pct, 2),
    )
    return verdict
