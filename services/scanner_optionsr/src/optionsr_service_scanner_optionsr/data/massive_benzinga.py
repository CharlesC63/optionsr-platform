"""Thin async client for Massive's Benzinga earnings calendar partner endpoint.

Only the small slice of Massive needed by the ``earnings_drift`` scanner
lives here. The broader :class:`optionsr_data.adapters.MassiveAdapter`
covers OHLC + reference data; the Benzinga partner endpoints are not
yet exposed there. We deliberately keep this client local so the
scanner service can ship without amending the frozen data lib.

Endpoint: ``GET /benzinga/v1/earnings`` (Benzinga partner via Massive).
Auth: ``Authorization: Bearer <MASSIVE_API_KEY>``.
"""

from __future__ import annotations

from typing import Any

import httpx


class MassiveBenzingaError(RuntimeError):
    """Raised when the Massive/Benzinga API returns a non-2xx response."""


class MassiveBenzingaClient:
    """Read-only Benzinga-via-Massive client.

    Pass an ``httpx.AsyncClient`` for tests; the default client uses the
    configured base URL and bearer token.
    """

    DEFAULT_BASE_URL = "https://api.massive.com"
    EARNINGS_PATH = "/benzinga/v1/earnings"

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")
        self._timeout = timeout
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Accept": "application/json",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def earnings_calendar(
        self,
        date_gte: str | None = None,
        date_lte: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Return a list of earnings calendar entries.

        Each entry typically carries ``ticker``, ``date``, ``time``
        ("bmo"/"amc"), ``eps_estimate``, ``eps_actual`` (post-print).
        """
        params: dict[str, Any] = {"limit": limit}
        if date_gte is not None:
            params["date.gte"] = date_gte
        if date_lte is not None:
            params["date.lte"] = date_lte
        try:
            response = await self._client.get(self.EARNINGS_PATH, params=params)
        except httpx.HTTPError as exc:
            raise MassiveBenzingaError(f"Massive request failed: {exc}") from exc
        if response.status_code >= 400:
            raise MassiveBenzingaError(
                f"Massive {response.status_code} on {self.EARNINGS_PATH}: {response.text[:200]}"
            )
        body = response.json()
        # The Benzinga shape is ``{"earnings": [...]}``; some Massive
        # mirrors wrap as ``{"results": [...]}``. Accept either.
        if isinstance(body, dict):
            for key in ("earnings", "results", "data"):
                inner = body.get(key)
                if isinstance(inner, list):
                    return [row for row in inner if isinstance(row, dict)]
        if isinstance(body, list):
            return [row for row in body if isinstance(row, dict)]
        return []


__all__ = ["MassiveBenzingaClient", "MassiveBenzingaError"]
