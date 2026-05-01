"""IBKR adapter — live market data and order routing via ``ib_async``.

Phase 0 stub. Phase 1 will wire ``ib_async`` and add reconnection, watchdog,
and account-snapshot helpers.
"""

from __future__ import annotations

from typing import Any

import pandas as pd


class IBKRAdapter:
    """Live broker adapter. Implements ``BarsSource``, ``OptionsChainSource``,
    and ``OrderRouter`` in Phase 1.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 7497, client_id: int = 1) -> None:
        self._host = host
        self._port = port
        self._client_id = client_id
        # TODO(phase-1): ib_async.IB() instance, connection lifecycle.

    def get_bars(
        self,
        symbol: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        bar_size: str,
    ) -> pd.DataFrame:
        raise NotImplementedError("IBKRAdapter.get_bars — Phase 1")

    def get_chain(
        self,
        symbol: str,
        as_of: pd.Timestamp,
        expiries: list[str] | None = None,
    ) -> pd.DataFrame:
        raise NotImplementedError("IBKRAdapter.get_chain — Phase 1")

    async def submit_order(self, order: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("IBKRAdapter.submit_order — Phase 1")

    async def cancel_all(self) -> int:
        raise NotImplementedError("IBKRAdapter.cancel_all — Phase 1")

    async def flatten_all_positions(self) -> int:
        raise NotImplementedError("IBKRAdapter.flatten_all_positions — Phase 1")
