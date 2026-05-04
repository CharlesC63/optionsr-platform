"""Async HTTP client for the Scanner-OptionsR service (M13b).

The Cockpit consumes the scanner catalog over HTTP exclusively. M13b
shipped two endpoints:

* ``GET /scanners`` (alias ``/scans``) — :class:`CatalogResponse`
  envelope listing every registered scanner with its title, thesis,
  data dependencies and ``ParamSpec`` knobs.
* ``GET /scanners/{id}`` — :class:`ScanResponse` envelope with up to
  50 ranked rows. Forward query params land on the scanner's
  ``ScanContext.params`` dict.

This client returns the JSON envelope dicts directly — Pydantic stays
on the upstream. Failures degrade to a :class:`ScannerClientError`
sentinel so the operator view can render a degraded card instead of
500-ing.

Caching policy (deliberate):

* :meth:`fetch_catalog` is wrapped in a 5s TTL in-memory cache. The
  catalog is deterministic for a single response window — it is built
  by introspecting the in-process scanner registry, so it never
  changes between deploys. A short TTL absorbs the burst of operator
  reloads without going stale.
* :meth:`run_scanner` is **never** cached. Results are time-sensitive
  ranked rows that the operator expects to be fresh every click.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
import structlog

logger = structlog.get_logger("cockpit_ui.scanner_client")


@dataclass(frozen=True)
class ScannerClientError(Exception):
    """Sentinel returned when an upstream call fails."""

    status: int
    detail: str

    def __str__(self) -> str:  # pragma: no cover - dataclass repr suffices
        return f"scanner_client {self.status}: {self.detail}"


class ScannerClient:
    """Thin async wrapper around ``httpx.AsyncClient`` for Scanner-OptionsR.

    Mirrors the shape of :class:`RiskClient` and :class:`ResearchClient`
    — same constructor, same ``aclose`` ownership semantics, same
    error-envelope policy. The catalog cache is bolted on top with a
    plain TTL so the wider ``TTLCache`` does not have to know about
    parameter-less calls.
    """

    _CATALOG_PATH = "/scanners"

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
        catalog_ttl_s: float = 5.0,
    ) -> None:
        if catalog_ttl_s < 0:
            raise ValueError("catalog_ttl_s must be non-negative")
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers={"Accept": "application/json"},
        )
        self._catalog_ttl = float(catalog_ttl_s)
        self._catalog_lock = threading.Lock()
        self._catalog_entry: tuple[float, dict[str, Any]] | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def catalog_ttl_s(self) -> float:
        return self._catalog_ttl

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------
    # health
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # catalog
    # ------------------------------------------------------------------

    def _catalog_cache_get(self) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._catalog_lock:
            entry = self._catalog_entry
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= now:
                self._catalog_entry = None
                return None
            return value

    def _catalog_cache_set(self, value: dict[str, Any]) -> None:
        expires_at = time.monotonic() + self._catalog_ttl
        with self._catalog_lock:
            self._catalog_entry = (expires_at, value)

    def invalidate_catalog_cache(self) -> None:
        """Drop any cached catalog payload (test hook + safety valve)."""
        with self._catalog_lock:
            self._catalog_entry = None

    async def fetch_catalog(self) -> dict[str, Any] | ScannerClientError:
        """Fetch the scanner catalog, with a 5s TTL in-memory cache.

        Returns the :class:`CatalogResponse`-shaped dict on success or a
        :class:`ScannerClientError` sentinel on any failure. Successful
        responses are cached for ``catalog_ttl_s`` seconds; errors are
        not cached so the next operator click retries cleanly.
        """
        cached = self._catalog_cache_get()
        if cached is not None:
            return cached

        try:
            response = await self._client.get(self._CATALOG_PATH)
        except httpx.HTTPError as exc:
            logger.warning("scanner_catalog_transport_error", error=str(exc))
            return ScannerClientError(status=599, detail=str(exc))
        if response.status_code >= 400:
            return ScannerClientError(
                status=response.status_code,
                detail=response.text or "upstream error",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            return ScannerClientError(status=502, detail=f"invalid JSON: {exc}")
        if not isinstance(payload, dict):
            return ScannerClientError(status=502, detail="payload was not an object")
        self._catalog_cache_set(payload)
        return payload

    # ------------------------------------------------------------------
    # run scanner
    # ------------------------------------------------------------------

    async def run_scanner(
        self,
        scanner_id: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any] | ScannerClientError:
        """GET ``/scanners/{id}`` with the given query params.

        Never cached — results are time-sensitive ranked rows.
        """
        query: dict[str, Any] = {}
        for key, value in (params or {}).items():
            if value is None:
                continue
            sval = str(value).strip()
            if sval == "":
                continue
            query[key] = sval
        try:
            response = await self._client.get(
                f"/scanners/{scanner_id}",
                params=query,
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "scanner_run_transport_error",
                scanner_id=scanner_id,
                error=str(exc),
            )
            return ScannerClientError(status=599, detail=str(exc))
        if response.status_code == 404:
            return ScannerClientError(
                status=404,
                detail=f"unknown scanner: {scanner_id}",
            )
        if response.status_code >= 400:
            return ScannerClientError(
                status=response.status_code,
                detail=response.text or "upstream error",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            return ScannerClientError(status=502, detail=f"invalid JSON: {exc}")
        if not isinstance(payload, dict):
            return ScannerClientError(status=502, detail="payload was not an object")
        return payload
