"""Async HTTP client for the Risk Agent ``/evaluate`` sidecar (M15).

The Cockpit's paper-trade ticket synchronously POSTs a candidate to the
Risk Agent and renders the gauntlet verdict. The endpoint contract is
defined in :mod:`risk.http_server` — see ``EvaluateRequest`` and
``evaluate_candidate`` for the response shape (``overall``, ``gates``,
``sizing``, ``book_caps``, ``no_trade_record``).

Failures degrade to a :class:`RiskClientError` envelope so the ticket
view can render a degraded card rather than 500.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import structlog

logger = structlog.get_logger("cockpit_ui.risk_client")


@dataclass(frozen=True)
class RiskClientError(Exception):
    """Sentinel returned when an upstream call fails."""

    status: int
    detail: str

    def __str__(self) -> str:  # pragma: no cover - dataclass repr suffices
        return f"risk_client {self.status}: {self.detail}"


class RiskClient:
    """Thin async wrapper around ``httpx.AsyncClient`` for ``/evaluate``."""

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
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )

    @property
    def base_url(self) -> str:
        return self._base_url

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def evaluate(
        self,
        candidate: dict[str, Any],
        portfolio_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any] | RiskClientError:
        """POST ``/evaluate`` with the candidate + optional snapshot."""
        body = {"candidate": candidate, "portfolio_snapshot": portfolio_snapshot}
        try:
            response = await self._client.post("/evaluate", json=body)
        except httpx.HTTPError as exc:
            logger.warning("risk_evaluate_transport_error", error=str(exc))
            return RiskClientError(status=599, detail=str(exc))
        if response.status_code >= 400:
            return RiskClientError(
                status=response.status_code,
                detail=response.text or "upstream error",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            return RiskClientError(status=502, detail=f"invalid JSON: {exc}")
        if not isinstance(payload, dict):
            return RiskClientError(status=502, detail="payload was not an object")
        return payload

    async def health(self) -> dict[str, Any] | None:
        """GET ``/health`` — None when unreachable."""
        try:
            response = await self._client.get("/health")
        except httpx.HTTPError as exc:
            logger.info("risk_health_transport_error", error=str(exc))
            return None
        if response.status_code >= 400:
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None
