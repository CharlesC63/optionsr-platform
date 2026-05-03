"""Event-driven backtest engine wrapper.

Sleeve-agnostic. Consumes an iterable of :class:`Decision` events and a
:class:`CostModel`, returns a :class:`FoldReport` summarizing trades, returns,
and risk metrics. Hooks are provided for triple-barrier exits and
sleeve-specific position management; both default to no-ops so callers can
adopt the engine incrementally.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml


@dataclass(frozen=True)
class Decision:
    """A single trading event consumed by the engine."""

    timestamp: pd.Timestamp
    symbol: str
    side: str  # "buy" or "sell" (engine treats short as -qty)
    quantity: int
    price: float
    instrument: str = "option"  # "option" or "equity"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CostModel:
    """Linear cost model loaded from ``config/costs.yaml``."""

    commission_per_contract: float = 0.65
    commission_per_share: float = 0.0035
    commission_min_per_trade: float = 1.0
    slippage_pct: float = 0.005
    exchange_fee_per_contract: float = 0.05

    @classmethod
    def from_yaml(cls, path: str | Path) -> CostModel:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        allowed = {
            "commission_per_contract",
            "commission_per_share",
            "commission_min_per_trade",
            "slippage_pct",
            "exchange_fee_per_contract",
        }
        kwargs = {k: float(v) for k, v in data.items() if k in allowed}
        return cls(**kwargs)

    def trade_cost(self, decision: Decision) -> tuple[float, float]:
        """Return (slippage_dollars, fees_dollars) for one decision."""
        notional = abs(decision.quantity) * decision.price
        slippage = notional * self.slippage_pct
        if decision.instrument == "option":
            commission = self.commission_per_contract * abs(decision.quantity)
            fees = self.exchange_fee_per_contract * abs(decision.quantity) + max(
                self.commission_min_per_trade, commission
            )
        else:
            commission = self.commission_per_share * abs(decision.quantity)
            fees = max(self.commission_min_per_trade, commission)
        return slippage, fees


@dataclass
class Trade:
    """Realized round-trip from an open + matching close decision."""

    open_ts: pd.Timestamp
    close_ts: pd.Timestamp
    symbol: str
    quantity: int
    open_price: float
    close_price: float
    gross_pnl: float
    slippage: float
    fees: float

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.slippage - self.fees


@dataclass(frozen=True)
class FoldReport:
    """Single-fold backtest output."""

    trades: list[Trade]
    returns: pd.Series
    sharpe: float
    max_dd: float
    n_trades: int
    gross_pnl: float
    net_pnl: float
    slippage_total: float
    fees_total: float


TripleBarrierFn = Callable[[Decision, "_Position"], Decision | None]
PositionHookFn = Callable[[Decision, "_Position"], None]


@dataclass
class _Position:
    symbol: str
    quantity: int = 0
    avg_price: float = 0.0
    open_ts: pd.Timestamp | None = None


class BacktestEngine:
    """Sleeve-agnostic event-driven backtest engine.

    Parameters
    ----------
    triple_barrier
        Optional callback invoked after every decision. Returns an additional
        ``Decision`` to inject (e.g. a stop-loss exit) or ``None``.
    position_hook
        Optional callback invoked after every decision. Receives the decision
        and the post-trade position; intended for sleeve-specific accounting.
    """

    def __init__(
        self,
        triple_barrier: TripleBarrierFn | None = None,
        position_hook: PositionHookFn | None = None,
    ) -> None:
        self._triple_barrier = triple_barrier
        self._position_hook = position_hook

    def run(
        self,
        decisions_stream: Iterable[Decision],
        cost_model: CostModel,
    ) -> FoldReport:
        positions: dict[str, _Position] = {}
        trades: list[Trade] = []
        slippage_total = 0.0
        fees_total = 0.0

        injected: list[Decision] = []
        decisions = list(decisions_stream)
        i = 0
        while i < len(decisions) or injected:
            if injected:
                d = injected.pop(0)
            else:
                d = decisions[i]
                i += 1

            slippage, fees = cost_model.trade_cost(d)
            slippage_total += slippage
            fees_total += fees

            pos = positions.setdefault(d.symbol, _Position(symbol=d.symbol))
            signed_qty = d.quantity if d.side == "buy" else -d.quantity

            if pos.quantity == 0:
                pos.quantity = signed_qty
                pos.avg_price = d.price
                pos.open_ts = d.timestamp
            elif (pos.quantity > 0 and signed_qty < 0) or (
                pos.quantity < 0 and signed_qty > 0
            ):
                close_qty = min(abs(pos.quantity), abs(signed_qty))
                direction = 1 if pos.quantity > 0 else -1
                gross = direction * close_qty * (d.price - pos.avg_price)
                trades.append(
                    Trade(
                        open_ts=pos.open_ts or d.timestamp,
                        close_ts=d.timestamp,
                        symbol=d.symbol,
                        quantity=close_qty * direction,
                        open_price=pos.avg_price,
                        close_price=d.price,
                        gross_pnl=float(gross),
                        slippage=float(slippage),
                        fees=float(fees),
                    )
                )
                remaining = abs(pos.quantity) - close_qty
                if remaining == 0:
                    pos.quantity = signed_qty + (
                        direction * close_qty
                    )  # zero, plus any over-close
                    if pos.quantity != 0:
                        pos.avg_price = d.price
                        pos.open_ts = d.timestamp
                    else:
                        pos.avg_price = 0.0
                        pos.open_ts = None
                else:
                    pos.quantity = direction * remaining
                    # avg_price unchanged on partial close
            else:
                new_qty = pos.quantity + signed_qty
                pos.avg_price = (
                    pos.avg_price * pos.quantity + d.price * signed_qty
                ) / new_qty
                pos.quantity = new_qty

            if self._position_hook is not None:
                self._position_hook(d, pos)

            if self._triple_barrier is not None:
                extra = self._triple_barrier(d, pos)
                if extra is not None:
                    injected.append(extra)

        gross_pnl = sum(t.gross_pnl for t in trades)
        net_pnl = sum(t.net_pnl for t in trades)
        returns = pd.Series([t.net_pnl for t in trades], dtype=float)
        sharpe = _sharpe_from_returns(returns)
        max_dd = _max_drawdown(returns)

        return FoldReport(
            trades=trades,
            returns=returns,
            sharpe=sharpe,
            max_dd=max_dd,
            n_trades=len(trades),
            gross_pnl=float(gross_pnl),
            net_pnl=float(net_pnl),
            slippage_total=float(slippage_total),
            fees_total=float(fees_total),
        )


def _sharpe_from_returns(returns: pd.Series) -> float:
    if len(returns) < 2:
        return 0.0
    std = float(returns.std(ddof=1))
    if std == 0.0:
        return 0.0
    return float(returns.mean() / std)


def _max_drawdown(returns: pd.Series) -> float:
    if len(returns) == 0:
        return 0.0
    equity = returns.cumsum().to_numpy(dtype=float)
    peak = np.maximum.accumulate(equity)
    drawdown = equity - peak
    if drawdown.size == 0:
        return 0.0
    dd = float(drawdown.min())
    return -dd if math.isfinite(dd) else 0.0
