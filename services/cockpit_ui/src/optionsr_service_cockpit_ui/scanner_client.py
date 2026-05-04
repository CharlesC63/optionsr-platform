"""HTTP client for the Scanner-OptionsR service.

As of M14 the scanner is a Phase-0 hello-world that exposes only
``/health`` and ``/version``. The catalog endpoint is deferred to a
follow-up; :meth:`fetch_catalog` returns an empty list with a
``deferred=True`` marker so the Scanner view can render a placeholder.
"""

from __future__ import annotations

from typing import Any

import httpx
import structlog

logger = structlog.get_logger("cockpit_ui.scanner_client")


class ScannerClient:
    """Thin async wrapper around ``httpx.AsyncClient`` for the scanner."""

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers={"Accept": "application/json"},
        )

    @property
    def base_url(self) -> str:
        return self._base_url

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def health(self) -> dict[str, Any] | None:
        """Return the scanner ``/health`` body, or ``None`` if unreachable."""
        try:
            response = await self._client.get("/health")
        except httpx.HTTPError as exc:
            logger.warning("scanner_health_transport_error", error=str(exc))
            return None
        if response.status_code >= 400:
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def fetch_catalog(self) -> dict[str, Any]:
        """Fetch the scanner catalog.

        The endpoint is not yet implemented upstream. We attempt a GET
        and fall back to a ``deferred=True`` marker so the cockpit can
        render a clear placeholder pointing operators at the follow-up.
        """
        try:
            response = await self._client.get("/scans")
        except httpx.HTTPError as exc:
            logger.info("scanner_catalog_unavailable", reason=str(exc))
            return {"deferred": True, "reason": "scanner /scans not implemented"}
        if response.status_code == 404:
            return {"deferred": True, "reason": "scanner /scans not implemented"}
        if response.status_code >= 400:
            return {
                "deferred": True,
                "reason": f"scanner returned {response.status_code}",
            }
        try:
            payload = response.json()
        except ValueError:
            return {"deferred": True, "reason": "scanner returned invalid JSON"}
        if isinstance(payload, dict):
            return payload
        return {"deferred": True, "reason": "scanner payload was not an object"}
