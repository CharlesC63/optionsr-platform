"""Tests for WalkForwardHarness — Lock 4 live cutover gate."""

from __future__ import annotations

import numpy as np
import pandas as pd
from optionsr_bt.walk_forward_harness import (
    WalkForwardConfig,
    WalkForwardHarness,
)


def _make_pnl(values: list[float], start: str = "2026-04-15") -> pd.Series:
    idx = pd.date_range(start=start, periods=len(values), freq="B")
    return pd.Series(values, index=idx, name="daily_pnl_pct")


def test_default_config_matches_lock_4() -> None:
    """Lock 4 thresholds: Sharpe > 0.8, max DD < 25%, >= 10 trades, 14d OOS."""
    cfg = WalkForwardConfig()
    assert cfg.min_sharpe == 0.8
    assert cfg.max_drawdown_pct_limit == 25.0
    assert cfg.min_trades == 10
    assert cfg.oos_window_trading_days == 14


def test_passing_sleeve_returns_passed_true() -> None:
    """A sleeve hitting all four thresholds passes."""
    # 14 trading days of consistent +0.4%/day P&L.
    pnl = _make_pnl([0.4] * 14)
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=15,
        oos_start=pnl.index[0],
        oos_end=pnl.index[-1],
        cpcv_validated=True,
    )
    assert r.passed is True
    assert r.sharpe_oos > 0.8


def test_low_sharpe_fails() -> None:
    """High volatility relative to mean should fail Sharpe gate."""
    rng = np.random.default_rng(42)
    pnl = _make_pnl(list(rng.normal(0.05, 2.0, 14)))  # mean 0.05%, vol 2%
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=12,
        oos_start=pnl.index[0],
        oos_end=pnl.index[-1],
    )
    assert r.passed is False
    assert r.criteria_results["sharpe"]["passed"] is False


def test_too_few_trades_fails() -> None:
    """Even good Sharpe fails if trade count < 10."""
    pnl = _make_pnl([0.4] * 14)
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=5,
        oos_start=pnl.index[0],
        oos_end=pnl.index[-1],
    )
    assert r.passed is False
    assert r.criteria_results["n_trades"]["passed"] is False


def test_drawdown_too_deep_fails() -> None:
    """Drawdown > 25% fails the gate."""
    # Big drawdown: -5% per day for 6 days, then recovery.
    pnl = _make_pnl([-5.0] * 6 + [0.5] * 8)
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=15,
        oos_start=pnl.index[0],
        oos_end=pnl.index[-1],
    )
    assert r.passed is False
    assert r.criteria_results["max_drawdown"]["passed"] is False
    assert r.max_drawdown_oos_pct > 25.0


def test_missing_cpcv_validation_fails() -> None:
    """cpcv_validated=False auto-fails regardless of other criteria."""
    pnl = _make_pnl([0.4] * 14)
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=15,
        oos_start=pnl.index[0],
        oos_end=pnl.index[-1],
        cpcv_validated=False,
    )
    assert r.passed is False
    assert r.criteria_results["cpcv"]["passed"] is False


def test_summary_line_format() -> None:
    """summary() produces a clean one-liner."""
    pnl = _make_pnl([0.4] * 14)
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=15,
        oos_start=pnl.index[0],
        oos_end=pnl.index[-1],
    )
    s = r.summary()
    assert "PASS" in s
    assert "Sleeve A" in s
    assert "trades=15" in s


def test_empty_pnl_returns_zero_sharpe() -> None:
    """Edge case: empty P&L series shouldn't crash."""
    pnl = pd.Series([], dtype=float)
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=0,
        oos_start=pd.Timestamp("2026-04-15"),
        oos_end=pd.Timestamp("2026-04-30"),
    )
    assert r.sharpe_oos == 0.0
    assert r.passed is False


def test_constant_pnl_handled() -> None:
    """Constant returns -> std=0 -> Sharpe should not divide by zero."""
    pnl = _make_pnl([0.5] * 14)
    h = WalkForwardHarness()
    r = h.run(
        sleeve_id="A",
        daily_pnl_pct=pnl,
        n_trades=15,
        oos_start=pnl.index[0],
        oos_end=pnl.index[-1],
    )
    # Constant returns: sigma=0, our impl returns 0 to avoid div by zero.
    # That fails sharpe gate, but the test verifies no crash.
    assert isinstance(r.sharpe_oos, float)
    assert not np.isnan(r.sharpe_oos)
    assert not np.isinf(r.sharpe_oos)
