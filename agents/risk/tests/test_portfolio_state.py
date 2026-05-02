"""Unit tests for :mod:`risk.portfolio_state`."""

from __future__ import annotations

import datetime

from risk.portfolio_state import OpenPosition, PortfolioState


def test_initial_state() -> None:
    p = PortfolioState(aum=10_000.0)
    snap = p.snapshot()
    assert snap.aum == 10_000.0
    assert snap.bp_used_dollars == 0.0
    assert snap.bp_remaining_dollars == 10_000.0
    assert snap.gross_delta == 0.0
    assert snap.net_delta == 0.0
    assert snap.gross_vega == 0.0
    assert snap.open_positions_count == 0


def test_set_aum_and_bp() -> None:
    p = PortfolioState(aum=10_000.0)
    p.set_aum(20_000.0)
    p.set_buying_power(50_000.0)
    snap = p.snapshot()
    assert snap.aum == 20_000.0
    assert snap.bp_remaining_dollars == 50_000.0


def test_reserve_and_release_pending() -> None:
    p = PortfolioState(aum=10_000.0)
    pos = p.reserve_pending(
        trade_id="t1",
        signal_id="s1",
        sleeve_id="A",
        underlying="SPY",
        contracts=5,
        cost_basis=500.0,
    )
    assert pos.status == "approved"
    assert p.snapshot().bp_used_dollars == 500.0
    assert p.daily_risk_dollars() == 500.0

    p.release_pending("t1")
    assert p.snapshot().bp_used_dollars == 0.0
    assert p.daily_risk_dollars() == 0.0
    # Idempotent
    p.release_pending("t1")


def test_apply_fill_with_existing_reservation() -> None:
    p = PortfolioState(aum=10_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s1",
        sleeve_id="A",
        underlying="SPY",
        contracts=5,
        cost_basis=500.0,
    )
    pos = p.apply_fill(
        trade_id="t1",
        signal_id="s1",
        sleeve_id="A",
        underlying="SPY",
        fill_quantity=5,
        fill_price=1.10,
        contract_multiplier=100.0,
        delta_per_contract=0.30,
        vega_per_contract=0.05,
    )
    assert pos.status == "filled"
    assert pos.cost_basis == 5 * 1.10 * 100.0
    assert pos.delta == 0.30 * 5
    assert pos.vega == 0.05 * 5
    snap = p.snapshot()
    assert snap.gross_delta == 1.5
    assert snap.gross_vega == 0.25


def test_apply_fill_without_reservation() -> None:
    """Race condition: fill arrives before reservation."""
    p = PortfolioState(aum=10_000.0)
    pos = p.apply_fill(
        trade_id="t2",
        signal_id="s2",
        sleeve_id="B",
        underlying="QQQ",
        fill_quantity=2,
        fill_price=2.00,
        contract_multiplier=100.0,
        delta_per_contract=-0.20,
        vega_per_contract=0.02,
    )
    assert pos.status == "filled"
    assert pos.cost_basis == 400.0
    assert p.snapshot().net_delta == -0.40


def test_close_position() -> None:
    p = PortfolioState(aum=10_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=100.0,
    )
    p.close_position("t1")
    assert p.snapshot().open_positions_count == 0
    p.close_position("nonexistent")  # idempotent


def test_per_sleeve_and_per_name_aggregation() -> None:
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s1",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=1_000.0,
    )
    p.reserve_pending(
        trade_id="t2",
        signal_id="s2",
        sleeve_id="A",
        underlying="QQQ",
        contracts=1,
        cost_basis=2_000.0,
    )
    p.reserve_pending(
        trade_id="t3",
        signal_id="s3",
        sleeve_id="MR",
        underlying="SPY",
        contracts=1,
        cost_basis=500.0,
    )
    snap = p.snapshot()
    assert snap.per_sleeve_dollars["A"] == 3_000.0
    assert snap.per_sleeve_dollars["MR"] == 500.0
    assert snap.per_underlying_dollars["SPY"] == 1_500.0
    assert snap.per_underlying_dollars["QQQ"] == 2_000.0


def test_positions_for_underlying_and_sleeve() -> None:
    p = PortfolioState(aum=10_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=100.0,
    )
    assert len(p.positions_for_underlying("SPY")) == 1
    assert len(p.positions_for_sleeve("A")) == 1
    assert p.get_position("t1") is not None
    assert p.get_position("nope") is None


def test_daily_risk_rolls_over() -> None:
    p = PortfolioState(aum=10_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=100.0,
    )
    assert p.daily_risk_dollars() == 100.0
    # Force roll-over by mutating internal date
    p._daily_risk_date = datetime.date(2000, 1, 1)
    assert p.daily_risk_dollars() == 0.0


def test_to_dict_summary() -> None:
    p = PortfolioState(aum=10_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=100.0,
    )
    summary = p.to_dict()
    assert summary["aum"] == 10_000.0
    assert summary["open_positions"] == 1
    assert summary["bp_used"] == 100.0
    assert summary["per_underlying"]["SPY"] == 100.0


def test_open_position_gross_dollars_property() -> None:
    pos = OpenPosition(
        trade_id="t",
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=-500.0,  # short combo / credit
    )
    assert pos.gross_dollars == 500.0
