"""Unusual Whales adapter — filter source plus read-only HTTP client.

The original Phase 0 contract still holds: UW must never *birth* a trade.
``UnusualWhalesAdapter.passes_filter`` remains the only side that the
recommendation engine is allowed to call. The read-only client surface
added below powers the M12 Visualization-SpotGamma service and other
read-only consumers (research lab, cockpit panels). It is intentionally
side-effect-free and never returns "buy/sell" intent.

All endpoints conform to the Unusual Whales API contract:

* Base URL: ``https://api.unusualwhales.com``
* ``Authorization: Bearer <token>`` header
* ``UW-CLIENT-API-ID: 100001`` header
* GET only

See :doc:`unusual-whales-api skill` for the canonical endpoint list.
"""

from __future__ import annotations

import os
from typing import Any

import httpx


class UnusualWhalesError(RuntimeError):
    """Raised when the UW API returns a non-2xx response."""


class UnusualWhalesAuthError(UnusualWhalesError):
    """Raised when no API key is available."""


class UnusualWhalesAdapter:
    """UW filter source. Implements ``TradeFilterSource``, nothing else.

    The read-only :class:`UnusualWhalesClient` companion class is the
    correct surface for visualization panels.
    """

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key

    def passes_filter(self, candidate: dict[str, Any]) -> bool:
        """Return True if the candidate trade passes the UW filter checks.

        Phase-0 stub: permissive. The real filter (premium dominance,
        adverse GEX context, contradictory dark pool, contradictory
        sweeps) lands with the live UW integration.
        """
        return True


class UnusualWhalesClient:
    """Thin read-only wrapper over the UW HTTP API.

    All methods are async, return raw decoded JSON ``data`` payloads,
    and never mutate state. The class is safe to share across coroutines.
    """

    DEFAULT_BASE_URL = "https://api.unusualwhales.com"
    CLIENT_ID = "100001"

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
    ) -> None:
        key = api_key or os.environ.get("UW_API_KEY")
        if not key:
            raise UnusualWhalesAuthError(
                "UW_API_KEY is not set; pass api_key= or set the env var."
            )
        self._api_key = key
        self._base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")
        self._timeout = timeout
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            headers=self._headers(),
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "UW-CLIENT-API-ID": self.CLIENT_ID,
            "Accept": "application/json",
        }

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise UnusualWhalesError(f"UW request failed: {exc}") from exc
        if response.status_code >= 400:
            raise UnusualWhalesError(
                f"UW {response.status_code} on {path}: {response.text[:200]}"
            )
        body = response.json()
        if isinstance(body, dict) and "data" in body:
            return body["data"]
        return body

    # ------------------------------------------------------------------
    # Panel-backing endpoints
    # ------------------------------------------------------------------

    async def spot_gex_by_strike(self, ticker: str) -> Any:
        """M01/M02 — strike-resolved spot gamma exposure."""
        return await self._get(f"/api/stock/{ticker.upper()}/spot-exposures/strike")

    async def greek_exposure_by_strike(self, ticker: str) -> Any:
        """M02 — static GEX by strike (call/put gamma OI etc)."""
        return await self._get(f"/api/stock/{ticker.upper()}/greek-exposure/strike")

    async def net_prem_ticks(self, ticker: str) -> Any:
        """M04 — intraday net call/put premium ticks per ticker."""
        return await self._get(f"/api/stock/{ticker.upper()}/net-prem-ticks")

    async def darkpool_recent(self, limit: int = 100) -> Any:
        """M05 — market-wide recent dark pool prints."""
        return await self._get("/api/darkpool/recent", params={"limit": limit})

    async def darkpool_for_ticker(self, ticker: str) -> Any:
        """M05 — dark pool prints for a single ticker."""
        return await self._get(f"/api/darkpool/{ticker.upper()}")

    async def flow_alerts(
        self,
        ticker: str | None = None,
        limit: int = 50,
        min_premium: int | None = None,
        is_otm: bool | None = None,
    ) -> Any:
        """M06 — unusual options flow alerts (with optional ticker filter)."""
        params: dict[str, Any] = {"limit": limit}
        if ticker is not None:
            params["ticker_symbol"] = ticker.upper()
        if min_premium is not None:
            params["min_premium"] = min_premium
        if is_otm is not None:
            params["is_otm"] = is_otm
        return await self._get("/api/option-trades/flow-alerts", params=params)

    async def option_contracts(self, ticker: str) -> Any:
        """M07 — option chain contracts list with OI for wall aggregation."""
        return await self._get(f"/api/stock/{ticker.upper()}/option-contracts")

    async def interpolated_iv(self, ticker: str) -> Any:
        """M08/M10 — interpolated IV per tenor (smile + term structure)."""
        return await self._get(f"/api/stock/{ticker.upper()}/interpolated-iv")

    async def greeks(self, ticker: str) -> Any:
        """M09 — strike+expiry resolved Greeks for a single ticker."""
        return await self._get(f"/api/stock/{ticker.upper()}/greeks")

    async def market_tide(self, interval_5m: bool = False) -> Any:
        """M11 — broad market sentiment composite."""
        return await self._get(
            "/api/market/market-tide", params={"interval_5m": interval_5m}
        )

    async def congress_recent_trades(self, limit: int = 100) -> Any:
        """M12 — politician trade overlay feed."""
        return await self._get("/api/congress/recent-trades", params={"limit": limit})

    async def insider_transactions(self, limit: int = 100) -> Any:
        """M12 — insider trade overlay feed."""
        return await self._get("/api/insider/transactions", params={"limit": limit})

    async def hottest_chains(
        self,
        limit: int = 25,
        min_premium: int | None = None,
        min_volume_oi_ratio: float | None = None,
    ) -> Any:
        """M13 — screener-driven hottest option chains."""
        params: dict[str, Any] = {"limit": limit}
        if min_premium is not None:
            params["min_premium"] = min_premium
        if min_volume_oi_ratio is not None:
            params["min_volume_oi_ratio"] = min_volume_oi_ratio
        return await self._get("/api/screener/option-contracts", params=params)
