"""Tests for the deterministic-mock harnesses.

Wave-4 outside-in seam: these tests pin the determinism contract that
Quant-K's Wave-5 replacement must preserve at the public boundary.
"""

from __future__ import annotations

from signal_research.harnesses import HarnessRequest, run_backtest, run_walk_forward
from signal_research.harnesses.backtest import HARNESS_ID as BACKTEST_HARNESS_ID
from signal_research.harnesses.walk_forward import HARNESS_ID as WF_HARNESS_ID

# ---------------------------------------------------------------------------
# Determinism contract
# ---------------------------------------------------------------------------


def test_backtest_is_deterministic(harness_request: HarnessRequest) -> None:
    """Same request → same result (call N times)."""
    a = run_backtest(harness_request)
    b = run_backtest(harness_request)
    c = run_backtest(harness_request)
    assert a == b == c


def test_walk_forward_is_deterministic(harness_request: HarnessRequest) -> None:
    """Same request → same result (call N times)."""
    a = run_walk_forward(harness_request)
    b = run_walk_forward(harness_request)
    c = run_walk_forward(harness_request)
    assert a == b == c


def test_backtest_different_requests_diverge(
    harness_request: HarnessRequest,
) -> None:
    """Distinct strategy IDs produce distinct results."""
    a = run_backtest(harness_request)
    b = run_backtest(
        HarnessRequest(
            sleeve_id=harness_request.sleeve_id,
            strategy_id="A.different.v1",
            regime_filter=harness_request.regime_filter,
            lookback_days=harness_request.lookback_days,
        )
    )
    assert a != b


def test_walk_forward_diverges_from_backtest(
    harness_request: HarnessRequest,
) -> None:
    """Walk-forward applies an OOS haircut on Sharpe + win rate."""
    bt = run_backtest(harness_request)
    wf = run_walk_forward(harness_request)
    # Walk-forward must always be ≤ backtest sharpe (haircut is multiplicative).
    assert wf.sharpe <= bt.sharpe + 1e-9
    # Win rate haircut is additive (-0.02 pp), bottoming at 0.
    assert wf.win_rate <= bt.win_rate + 1e-9


# ---------------------------------------------------------------------------
# Harness ID stamping
# ---------------------------------------------------------------------------


def test_backtest_stamps_harness_id(harness_request: HarnessRequest) -> None:
    res = run_backtest(harness_request)
    assert res.harness_id == BACKTEST_HARNESS_ID == "backtest.v1"


def test_walk_forward_stamps_harness_id(harness_request: HarnessRequest) -> None:
    res = run_walk_forward(harness_request)
    assert res.harness_id == WF_HARNESS_ID == "walk_forward.v1"


# ---------------------------------------------------------------------------
# Output range validations (mirror schema constraints)
# ---------------------------------------------------------------------------


def test_backtest_win_rate_in_unit_interval() -> None:
    for strategy_id in (f"A.s.{i}" for i in range(20)):
        res = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=strategy_id,
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        assert 0.0 <= res.win_rate <= 1.0


def test_backtest_kelly_in_unit_interval() -> None:
    for strategy_id in (f"A.s.{i}" for i in range(20)):
        res = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=strategy_id,
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        assert 0.0 <= res.kelly_fraction <= 1.0


def test_backtest_max_dd_in_unit_interval() -> None:
    for strategy_id in (f"A.s.{i}" for i in range(20)):
        res = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=strategy_id,
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        assert 0.0 <= res.max_dd <= 1.0


def test_backtest_n_trades_floor_is_five() -> None:
    """Tiny lookback windows still produce at least 5 trades."""
    res = run_backtest(
        HarnessRequest(
            sleeve_id="A",
            strategy_id="A.s.tiny",
            regime_filter="unconditional",
            lookback_days=5,
        )
    )
    assert res.n_trades >= 5


def test_backtest_n_trades_scales_with_lookback() -> None:
    """Larger lookback should generally produce more trades."""
    short = run_backtest(
        HarnessRequest(
            sleeve_id="A",
            strategy_id="A.s.constant",
            regime_filter="unconditional",
            lookback_days=63,
        )
    )
    long = run_backtest(
        HarnessRequest(
            sleeve_id="A",
            strategy_id="A.s.constant",
            regime_filter="unconditional",
            lookback_days=2520,
        )
    )
    assert long.n_trades > short.n_trades


# ---------------------------------------------------------------------------
# Regime filter and evidence are part of the seed
# ---------------------------------------------------------------------------


def test_backtest_regime_filter_is_part_of_seed() -> None:
    a = run_backtest(
        HarnessRequest(
            sleeve_id="A",
            strategy_id="A.same",
            regime_filter="risk_on_low_vol",
            lookback_days=252,
        )
    )
    b = run_backtest(
        HarnessRequest(
            sleeve_id="A",
            strategy_id="A.same",
            regime_filter="risk_off",
            lookback_days=252,
        )
    )
    assert a != b


def test_backtest_evidence_is_part_of_seed() -> None:
    a = run_backtest(
        HarnessRequest(
            sleeve_id="A",
            strategy_id="A.same",
            regime_filter="risk_on_low_vol",
            lookback_days=252,
            evidence="ev_a",
        )
    )
    b = run_backtest(
        HarnessRequest(
            sleeve_id="A",
            strategy_id="A.same",
            regime_filter="risk_on_low_vol",
            lookback_days=252,
            evidence="ev_b",
        )
    )
    assert a != b


# ---------------------------------------------------------------------------
# Walk-forward post-hoc adjustments
# ---------------------------------------------------------------------------


def test_walk_forward_preserves_n_trades(harness_request: HarnessRequest) -> None:
    """OOS haircut affects metrics; n_trades passes through unchanged."""
    bt = run_backtest(harness_request)
    wf = run_walk_forward(harness_request)
    assert bt.n_trades == wf.n_trades


def test_walk_forward_preserves_max_dd(harness_request: HarnessRequest) -> None:
    bt = run_backtest(harness_request)
    wf = run_walk_forward(harness_request)
    assert bt.max_dd == wf.max_dd


def test_walk_forward_preserves_kelly(harness_request: HarnessRequest) -> None:
    bt = run_backtest(harness_request)
    wf = run_walk_forward(harness_request)
    assert bt.kelly_fraction == wf.kelly_fraction


def test_walk_forward_clamps_win_rate_at_zero() -> None:
    """A backtest with a tiny win rate cannot produce a negative WF win rate."""
    # Sweep many strategies; the haircut is -0.02 so a base win rate <0.02
    # would underflow. We assert non-negativity across the whole sweep.
    for i in range(50):
        wf = run_walk_forward(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.sweep.{i}",
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        assert wf.win_rate >= 0.0


def test_walk_forward_deflated_sharpe_handles_none() -> None:
    """When the backtest's deflated_sharpe is None (negative sharpe path),
    the WF result also carries None."""
    # The deflated_sharpe is set to None when sharpe < 0. Find an example.
    saw_none = False
    for i in range(200):
        bt = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.scan.{i}",
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        if bt.deflated_sharpe is None:
            wf = run_walk_forward(
                HarnessRequest(
                    sleeve_id="A",
                    strategy_id=f"A.scan.{i}",
                    regime_filter="unconditional",
                    lookback_days=252,
                )
            )
            assert wf.deflated_sharpe is None
            saw_none = True
            break
    assert saw_none, "Sweep must produce at least one negative-sharpe sample"
