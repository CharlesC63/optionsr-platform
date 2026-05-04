"""Async HTTP client for the Research Lab service (M16).

The Cockpit consumes the Lab's read-only ``/proposals`` surface so it
can render a list of authored ideas plus per-proposal pre-fills for the
paper-trade ticket. Failures degrade to a documented error envelope —
the Cockpit never 500s on a flaky upstream.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import structlog

logger = structlog.get_logger("cockpit_ui.research_client")


@dataclass(frozen=True)
class ResearchClientError(Exception):
    """Sentinel returned when an upstream call fails."""

    status: int
    detail: str

    def __str__(self) -> str:  # pragma: no cover - dataclass repr suffices
        return f"research_client {self.status}: {self.detail}"


class ResearchClient:
    """Thin async wrapper around ``httpx.AsyncClient`` for the lab."""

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

    async def list_proposals(self) -> dict[str, Any] | ResearchClientError:
        """Return the lab's catalog of proposals (or an error envelope)."""
        try:
            response = await self._client.get("/proposals")
        except httpx.HTTPError as exc:
            logger.warning("research_list_transport_error", error=str(exc))
            return ResearchClientError(status=599, detail=str(exc))
        if response.status_code >= 400:
            return ResearchClientError(
                status=response.status_code,
                detail=response.text or "upstream error",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            return ResearchClientError(status=502, detail=f"invalid JSON: {exc}")
        if not isinstance(payload, dict):
            return ResearchClientError(status=502, detail="payload was not an object")
        return payload

    async def get_proposal(self, proposal_id: str) -> dict[str, Any] | ResearchClientError:
        """Fetch one proposal record by id."""
        try:
            response = await self._client.get(f"/proposals/{proposal_id}")
        except httpx.HTTPError as exc:
            logger.warning(
                "research_get_transport_error",
                error=str(exc),
                proposal_id=proposal_id,
            )
            return ResearchClientError(status=599, detail=str(exc))
        if response.status_code == 404:
            return ResearchClientError(status=404, detail="proposal not found")
        if response.status_code >= 400:
            return ResearchClientError(
                status=response.status_code,
                detail=response.text or "upstream error",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            return ResearchClientError(status=502, detail=f"invalid JSON: {exc}")
        if not isinstance(payload, dict):
            return ResearchClientError(status=502, detail="payload was not an object")
        return payload
