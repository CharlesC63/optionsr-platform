"""HTTP client for the Visualization-SpotGamma service (M01-M13).

The Cockpit consumes the viz service exclusively over HTTP. Every
panel is fetched through :class:`VizClient`, which folds a TTL cache
in front of the upstream call so repeated polls do not stampede the
backend. Failures are captured as :class:`PanelError` envelopes so
templates can render a degraded card rather than a 500.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from .cache import TTLCache

logger = structlog.get_logger("cockpit_ui.viz_client")


@dataclass(frozen=True)
class PanelError:
    """Sentinel returned when an upstream panel fetch fails.

    The cockpit renders an error card using the ``status`` and ``detail``
    fields. ``panel`` matches the catalog id (``"M01"``…``"M13"``) so
    templates can branch on it.
    """

    panel: str
    status: int
    detail: str


# Authoritative panel catalog as built in M12. The brief's plan-numbering
# was stale; this is the truth-on-disk per
# ``services/visualization_spotgamma/src/.../schemas/panels.py``.
PANEL_PATHS: dict[str, str] = {
    "M01": "/panels/m01",  # GEX surface
    "M02": "/panels/m02",  # Net gamma profile (bowl)
    "M03": "/panels/m03",  # GEX regime
    "M04": "/panels/m04",  # Net premium flow
    "M05": "/panels/m05",  # Dark pool prints
    "M06": "/panels/m06",  # Flow tape
    "M07": "/panels/m07",  # Option walls
    "M08": "/panels/m08",  # IV smile
    "M09": "/panels/m09",  # Greeks panel
    "M10": "/panels/m10",  # Term structure
    "M11": "/panels/m11",  # Market tide
    "M12": "/panels/m12",  # Politician/insider
    "M13": "/panels/m13",  # Hottest chains
}


class VizClient:
    """Thin async wrapper around ``httpx.AsyncClient`` plus a TTL cache."""

    def __init__(
        self,
        base_url: str,
        *,
        cache: TTLCache,
        client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._cache = cache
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

    async def fetch_panel(
        self,
        panel: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any] | PanelError:
        """Fetch ``panel`` (e.g. ``"M01"``) with the given query params.

        Returns the JSON envelope on success or a :class:`PanelError`
        sentinel on any failure. Successful responses are cached for
        ``cache.ttl`` seconds keyed by ``(panel, sorted-params)``.
        """
        path = PANEL_PATHS.get(panel.upper())
        if path is None:
            return PanelError(panel=panel, status=404, detail=f"unknown panel id {panel!r}")

        params = params or {}
        key = (panel.upper(), tuple(sorted(params.items())))
        cached = self._cache.get(key)
        if cached is not None:
            assert isinstance(cached, dict)
            return cached

        try:
            response = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            logger.warning(
                "panel_fetch_transport_error",
                panel=panel,
                path=path,
                error=str(exc),
            )
            return PanelError(panel=panel, status=503, detail=f"viz transport error: {exc}")

        if response.status_code >= 400:
            logger.warning(
                "panel_fetch_status_error",
                panel=panel,
                path=path,
                status=response.status_code,
            )
            return PanelError(
                panel=panel,
                status=response.status_code,
                detail=f"viz returned {response.status_code}",
            )

        try:
            payload = response.json()
        except ValueError as exc:
            return PanelError(panel=panel, status=502, detail=f"invalid JSON: {exc}")

        if not isinstance(payload, dict):
            return PanelError(panel=panel, status=502, detail="viz payload was not an object")

        self._cache.set(key, payload)
        return payload

    async def health(self) -> dict[str, Any] | PanelError:
        """Return the viz service ``/health`` payload, or a PanelError."""
        try:
            response = await self._client.get("/health")
        except httpx.HTTPError as exc:
            return PanelError(panel="health", status=503, detail=str(exc))
        if response.status_code >= 400:
            return PanelError(
                panel="health",
                status=response.status_code,
                detail=f"viz returned {response.status_code}",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            return PanelError(panel="health", status=502, detail=f"invalid JSON: {exc}")
        if not isinstance(payload, dict):
            return PanelError(panel="health", status=502, detail="viz payload was not an object")
        return payload
