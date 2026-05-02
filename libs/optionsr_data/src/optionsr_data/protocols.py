"""Adapter protocols.

Locked rule: UW is a filter, never a trigger. The protocol split below
encodes that rule at the type level.

* :class:`BarsSource` — historical OHLCV. Implemented by Massive and IBKR.
* :class:`OptionsChainSource` — chain snapshots. Implemented by IBKR (live)
  and Massive (research).
* :class:`TradeFilterSource` — kill-or-pass filter on a candidate trade.
  Implemented by UW only. Does NOT emit signals.
* :class:`OrderRouter` — submits orders. Implemented by IBKR via ``ib_async``.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class BarsSource(Protocol):
    """Historical OHLCV source."""

    def get_bars(
        self,
        symbol: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        bar_size: str,
    ) -> pd.DataFrame:
        """Return a DataFrame with columns ``open, high, low, close, volume``."""
        ...


@runtime_checkable
class OptionsChainSource(Protocol):
    """Options chain snapshot source."""

    def get_chain(
        self, symbol: str, as_of: pd.Timestamp, expiries: list[str] | None = None
    ) -> pd.DataFrame:
        """Return a DataFrame with one row per (expiry, strike, right)."""
        ...


@runtime_checkable
class TradeFilterSource(Protocol):
    """A filter that returns kill-or-pass on a candidate trade.

    Critical: this protocol returns ``bool``. It does not emit trades.
    UW data is allowed only to implement this interface.
    """

    def passes_filter(self, candidate: dict[str, Any]) -> bool:
        """Return True if the candidate trade passes the UW filter."""
        ...


@runtime_checkable
class OrderRouter(Protocol):
    """Order submission router. IBKR via ``ib_async`` is the only live
    implementation."""

    async def submit_order(self, order: dict[str, Any]) -> dict[str, Any]:
        """Submit an order. Return broker-side fill or status response."""
        ...

    async def cancel_all(self) -> int:
        """Cancel all open orders. Return count cancelled."""
        ...

    async def flatten_all_positions(self) -> int:
        """Close all open positions at market. Return count flattened.
        This is the kill-switch entry point."""
        ...
