"""Unusual Whales adapter — filter only, never a trigger.

Phase 0 stub. Phase 1 will fill in the HTTP client, auth, and the specific
filter checks used by the recommendation engine: premium dominance, GEX
context, dark pool prints, sweep activity.

This adapter intentionally does NOT expose ``get_signals`` or any method
that could birth a trade. It only exposes :meth:`passes_filter`.
"""

from __future__ import annotations

from typing import Any


class UnusualWhalesAdapter:
    """UW filter source. Implements ``TradeFilterSource``, nothing else."""

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key
        # TODO(phase-1): httpx client.

    def passes_filter(self, candidate: dict[str, Any]) -> bool:
        """Return True if the candidate trade passes the UW filter checks.

        Filter checks (Phase 1):

        * Premium dominance on the side matching the candidate's direction
        * GEX context not adverse (e.g. negative-gamma regime for trends)
        * No anomalous dark pool prints against the position
        * Sweep activity not contradictory

        For Phase 0, this stub returns True so end-to-end smoke flows can
        run without UW credentials.
        """
        # TODO(phase-1): real checks. Phase 0 is permissive.
        return True
