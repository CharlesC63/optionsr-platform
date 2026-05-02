"""Massive adapter — research-only historical options data.

Phase 0 stub. Phase 1 will fill in the HTTP client, auth, rate limiting,
caching, and the chain-by-expiry retrieval flow.
"""

from __future__ import annotations

import pandas as pd


class MassiveAdapter:
    """Research-only historical adapter. Never used in the live path."""

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key
        # TODO(phase-1): httpx client, retry/backoff, response cache.

    def get_bars(
        self,
        symbol: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        bar_size: str,
    ) -> pd.DataFrame:
        # TODO(phase-1): call Massive REST endpoint, normalize to OHLCV.
        raise NotImplementedError("MassiveAdapter.get_bars — Phase 1")

    def get_chain(
        self,
        symbol: str,
        as_of: pd.Timestamp,
        expiries: list[str] | None = None,
    ) -> pd.DataFrame:
        # TODO(phase-1): call Massive chain endpoint, normalize.
        raise NotImplementedError("MassiveAdapter.get_chain — Phase 1")
