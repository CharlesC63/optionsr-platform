"""Tests for the event-driven backtest engine."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from optionsr_bt.engine import (
    BacktestEngine,
    CostModel,
    Decision,
    FoldReport,
    Trade,
)


def _ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s)


class TestCostModel:
    def test_default_values(self) -> None:
        cm = CostModel()
        assert cm.commission_per_contract == 0.65
        assert cm.slippage_pct == 0.005

    def test_loads_from_yaml(self, tmp_path: Path) -> None:
        path = tmp_path / "costs.yaml"
        path.write_text(
            "commission_per_contract: 1.0\nslippage_pct: 0.01\nexchange_fee_per_contract: 0.1\n"
        )
        cm = CostModel.from_yaml(path)
        assert cm.commission_per_contract == 1.0
        assert cm.slippage_pct == 0.01

    def test_loads_from_repo_costs_yaml(self) -> None:
        # config/costs.yaml lives in the repo root; this test pins the
        # contract that the engine expects.
        repo_root = Path(__file__).resolve().parents[3]
        costs = repo_root / "config" / "costs.yaml"
        if not costs.exists():
            pytest.skip("config/costs.yaml not found")
        cm = CostModel.from_yaml(costs)
        assert cm.commission_per_contract > 0
        assert 0.0 <= cm.slippage_pct < 1.0

    def test_trade_cost_options(self) -> None:
        cm = CostModel(
            commission_per_contract=0.65,
            slippage_pct=0.01,
            exchange_fee_per_contract=0.05,
            commission_min_per_trade=1.0,
        )
        d = Decision(
            timestamp=_ts("2024-01-01"),
            symbol="SPY",
            side="buy",
            quantity=10,
            price=5.0,
            instrument="option",
        )
        slip, fees = cm.trade_cost(d)
        assert slip == pytest.approx(10 * 5.0 * 0.01)  # 0.50
        assert fees > 0

    def test_trade_cost_equity(self) -> None:
        cm = CostModel(commission_per_share=0.005, slippage_pct=0.0)
        d = Decision(
            timestamp=_ts("2024-01-01"),
            symbol="SPY",
            side="buy",
            quantity=100,
            price=400.0,
            instrument="equity",
        )
        slip, fees = cm.trade_cost(d)
        assert slip == 0.0
        assert fees >= max(1.0, 0.005 * 100)


class TestEngineRun:
    def test_simple_round_trip_produces_one_trade(self) -> None:
        engine = BacktestEngine()
        cm = CostModel(
            slippage_pct=0.0,
            commission_per_contract=0.0,
            exchange_fee_per_contract=0.0,
            commission_min_per_trade=0.0,
        )
        decisions = [
            Decision(_ts("2024-01-01"), "SPY", "buy", 10, 5.0),
            Decision(_ts("2024-01-02"), "SPY", "sell", 10, 6.0),
        ]
        report = engine.run(decisions, cm)
        assert isinstance(report, FoldReport)
        assert report.n_trades == 1
        assert report.gross_pnl == pytest.approx(10.0)  # 10*(6-5)
        assert report.net_pnl == pytest.approx(10.0)

    def test_costs_reduce_net_pnl(self) -> None:
        engine = BacktestEngine()
        cm = CostModel()
        decisions = [
            Decision(_ts("2024-01-01"), "SPY", "buy", 10, 5.0),
            Decision(_ts("2024-01-02"), "SPY", "sell", 10, 6.0),
        ]
        report = engine.run(decisions, cm)
        assert report.gross_pnl == pytest.approx(10.0)
        assert report.net_pnl < report.gross_pnl
        assert report.slippage_total > 0
        assert report.fees_total > 0

    def test_short_position_round_trip(self) -> None:
        engine = BacktestEngine()
        cm = CostModel(
            slippage_pct=0.0,
            commission_per_contract=0.0,
            exchange_fee_per_contract=0.0,
            commission_min_per_trade=0.0,
        )
        decisions = [
            Decision(_ts("2024-01-01"), "SPY", "sell", 10, 5.0),
            Decision(_ts("2024-01-02"), "SPY", "buy", 10, 4.0),
        ]
        report = engine.run(decisions, cm)
        assert report.n_trades == 1
        assert report.gross_pnl == pytest.approx(10.0)  # short profit

    def test_partial_close(self) -> None:
        engine = BacktestEngine()
        cm = CostModel(
            slippage_pct=0.0,
            commission_per_contract=0.0,
            exchange_fee_per_contract=0.0,
            commission_min_per_trade=0.0,
        )
        decisions = [
            Decision(_ts("2024-01-01"), "SPY", "buy", 10, 5.0),
            Decision(_ts("2024-01-02"), "SPY", "sell", 4, 6.0),
        ]
        report = engine.run(decisions, cm)
        assert report.n_trades == 1
        assert report.trades[0].quantity == 4
        assert report.gross_pnl == pytest.approx(4.0)

    def test_average_price_on_pyramid(self) -> None:
        engine = BacktestEngine()
        cm = CostModel(
            slippage_pct=0.0,
            commission_per_contract=0.0,
            exchange_fee_per_contract=0.0,
            commission_min_per_trade=0.0,
        )
        decisions = [
            Decision(_ts("2024-01-01"), "SPY", "buy", 10, 5.0),
            Decision(_ts("2024-01-02"), "SPY", "buy", 10, 7.0),  # avg -> 6
            Decision(_ts("2024-01-03"), "SPY", "sell", 20, 8.0),
        ]
        report = engine.run(decisions, cm)
        assert report.n_trades == 1
        assert report.gross_pnl == pytest.approx(40.0)  # 20*(8-6)

    def test_empty_stream(self) -> None:
        report = BacktestEngine().run([], CostModel())
        assert report.n_trades == 0
        assert report.gross_pnl == 0.0
        assert report.net_pnl == 0.0
        assert report.sharpe == 0.0
        assert report.max_dd == 0.0

    def test_sharpe_zero_when_one_trade(self) -> None:
        engine = BacktestEngine()
        cm = CostModel(
            slippage_pct=0.0,
            commission_per_contract=0.0,
            exchange_fee_per_contract=0.0,
            commission_min_per_trade=0.0,
        )
        decisions = [
            Decision(_ts("2024-01-01"), "SPY", "buy", 1, 5.0),
            Decision(_ts("2024-01-02"), "SPY", "sell", 1, 6.0),
        ]
        report = engine.run(decisions, cm)
        assert report.sharpe == 0.0  # std undefined for n=1

    def test_max_drawdown_tracks_worst_dip(self) -> None:
        engine = BacktestEngine()
        cm = CostModel(
            slippage_pct=0.0,
            commission_per_contract=0.0,
            exchange_fee_per_contract=0.0,
            commission_min_per_trade=0.0,
        )
        decisions = [
            Decision(_ts("2024-01-01"), "A", "buy", 1, 10.0),
            Decision(_ts("2024-01-02"), "A", "sell", 1, 15.0),  # +5
            Decision(_ts("2024-01-03"), "B", "buy", 1, 10.0),
            Decision(_ts("2024-01-04"), "B", "sell", 1, 7.0),  # -3
            Decision(_ts("2024-01-05"), "C", "buy", 1, 10.0),
            Decision(_ts("2024-01-06"), "C", "sell", 1, 12.0),  # +2
        ]
        report = engine.run(decisions, cm)
        assert report.n_trades == 3
        assert report.max_dd == pytest.approx(3.0)

    def test_triple_barrier_hook_injects_decision(self) -> None:
        injected_calls: list[str] = []

        def barrier(d, pos):
            if d.side == "buy" and pos.quantity > 0 and d.symbol == "X":
                injected_calls.append("triggered")
                return Decision(
                    timestamp=d.timestamp + pd.Timedelta(days=1),
                    symbol=d.symbol,
                    side="sell",
                    quantity=d.quantity,
                    price=d.price * 1.05,
                )
            return None

        engine = BacktestEngine(triple_barrier=barrier)
        cm = CostModel(
            slippage_pct=0.0,
            commission_per_contract=0.0,
            exchange_fee_per_contract=0.0,
            commission_min_per_trade=0.0,
        )
        report = engine.run([Decision(_ts("2024-01-01"), "X", "buy", 1, 10.0)], cm)
        assert injected_calls == ["triggered"]
        assert report.n_trades == 1
        assert report.gross_pnl == pytest.approx(0.5)

    def test_position_hook_called_per_decision(self) -> None:
        seen = []

        def hook(d, pos):
            seen.append((d.symbol, pos.quantity))

        engine = BacktestEngine(position_hook=hook)
        engine.run(
            [
                Decision(_ts("2024-01-01"), "Y", "buy", 5, 10.0),
                Decision(_ts("2024-01-02"), "Y", "sell", 5, 11.0),
            ],
            CostModel(),
        )
        assert seen == [("Y", 5), ("Y", 0)]


class TestTrade:
    def test_net_pnl_property(self) -> None:
        t = Trade(
            open_ts=_ts("2024-01-01"),
            close_ts=_ts("2024-01-02"),
            symbol="X",
            quantity=1,
            open_price=10.0,
            close_price=15.0,
            gross_pnl=5.0,
            slippage=0.5,
            fees=0.25,
        )
        assert t.net_pnl == pytest.approx(4.25)
