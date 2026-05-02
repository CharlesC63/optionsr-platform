"""Tests for walk_forward_runner: BacktestResult -> WalkForwardResult bridge."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import pytest
from optionsr_bt.walk_forward_runner import (
    WalkForwardRunnerConfig,
    aggregate_daily_pnl_pct,
    run_walk_forward_on_backtest,
)


@dataclass
class FakeTrade:
    exit_ts: pd.Timestamp
    pnl_dollars: float


@dataclass
class FakeResult:
    trades: list[FakeTrade]
    starting_capital_usd: float


def test_aggregate_daily_pnl_pct_basic() -> None:
    """Trades within the OOS window contribute to the daily series."""
    trades = [
        FakeTrade(pd.Timestamp("2026-04-15"), 60.0),  # +1% on $6k
        FakeTrade(pd.Timestamp("2026-04-15"), 30.0),  # +0.5% same day
        FakeTrade(pd.Timestamp("2026-04-17"), -120.0),  # -2%
    ]
    daily = aggregate_daily_pnl_pct(
        trades,
        starting_capital_usd=6000.0,
        oos_start=pd.Timestamp("2026-04-15"),
        oos_end=pd.Timestamp("2026-04-20"),
    )
    assert pytest.approx(daily.loc[pd.Timestamp("2026-04-15")]) == 1.5
    assert pytest.approx(daily.loc[pd.Timestamp("2026-04-17")]) == -2.0
    # Other days are 0
    assert pytest.approx(daily.loc[pd.Timestamp("2026-04-16")]) == 0.0


def test_aggregate_excludes_trades_outside_window() -> None:
    """Trades with exits outside [oos_start, oos_end] are dropped."""
    trades = [
        FakeTrade(pd.Timestamp("2026-04-01"), 1000.0),  # before OOS
        FakeTrade(pd.Timestamp("2026-04-15"), 60.0),  # in OOS
        FakeTrade(pd.Timestamp("2026-05-01"), 1000.0),  # after OOS
    ]
    daily = aggregate_daily_pnl_pct(
        trades,
        starting_capital_usd=6000.0,
        oos_start=pd.Timestamp("2026-04-14"),
        oos_end=pd.Timestamp("2026-04-20"),
    )
    assert daily.sum() == pytest.approx(1.0)


def test_aggregate_zero_capital_raises() -> None:
    """starting_capital_usd <= 0 must raise."""
    with pytest.raises(ValueError, match="must be > 0"):
        aggregate_daily_pnl_pct(
            [],
            starting_capital_usd=0.0,
            oos_start=pd.Timestamp("2026-04-15"),
            oos_end=pd.Timestamp("2026-04-20"),
        )


def test_runner_passes_when_backtest_clears_lock_4() -> None:
    """A clean profitable backtest with >= 10 trades passes."""
    # 14 trading days, 1 trade per day, +0.4% each.
    days = pd.date_range("2026-04-15", periods=14, freq="B")
    trades = [FakeTrade(d, 24.0) for d in days]  # +0.4% on $6k
    result = FakeResult(trades=trades, starting_capital_usd=6000.0)

    verdict = run_walk_forward_on_backtest(
        result,
        sleeve_id="A",
        oos_start=days[0],
        oos_end=days[-1],
        cpcv_validated=True,
    )
    assert verdict.passed is True
    assert verdict.sharpe_oos > 0.8


def test_runner_fails_on_too_few_trades() -> None:
    """< 10 trades fails the n_trades gate."""
    days = pd.date_range("2026-04-15", periods=14, freq="B")
    trades = [FakeTrade(d, 24.0) for d in days[:5]]  # only 5 trades
    result = FakeResult(trades=trades, starting_capital_usd=6000.0)

    verdict = run_walk_forward_on_backtest(
        result,
        sleeve_id="A",
        oos_start=days[0],
        oos_end=days[-1],
        cpcv_validated=True,
    )
    assert verdict.passed is False
    assert verdict.criteria_results["n_trades"]["passed"] is False


def test_runner_fails_on_missing_cpcv() -> None:
    """cpcv_validated=False auto-fails per Lock 4."""
    days = pd.date_range("2026-04-15", periods=14, freq="B")
    trades = [FakeTrade(d, 24.0) for d in days]
    result = FakeResult(trades=trades, starting_capital_usd=6000.0)

    verdict = run_walk_forward_on_backtest(
        result,
        sleeve_id="A",
        oos_start=days[0],
        oos_end=days[-1],
        cpcv_validated=False,
    )
    assert verdict.passed is False


def test_runner_zero_capital_raises() -> None:
    """fail_on_zero_capital catches mis-wired backtests."""
    result = FakeResult(trades=[], starting_capital_usd=0.0)
    with pytest.raises(ValueError, match="starting_capital_usd"):
        run_walk_forward_on_backtest(
            result,
            sleeve_id="A",
            oos_start=pd.Timestamp("2026-04-15"),
            oos_end=pd.Timestamp("2026-04-29"),
            cpcv_validated=True,
        )


def test_runner_uses_default_lock_4_config_unless_overridden() -> None:
    """The runner accepts a custom config but defaults to Lock 4."""
    cfg = WalkForwardRunnerConfig()
    assert cfg.harness_config.min_sharpe == 0.8
    assert cfg.harness_config.max_drawdown_pct_limit == 25.0
    assert cfg.harness_config.min_trades == 10
