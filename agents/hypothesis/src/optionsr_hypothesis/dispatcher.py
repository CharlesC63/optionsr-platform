"""Dispatcher — regime → applicable sleeves fan-out.

Per Master Plan v2 §2.3, on every market-data tick (or 30s schedule
during RTH) the Hypothesis Agent:

1. Reads the current regime context.
2. Computes the set of *applicable* sleeves whose declared
   :class:`hypothesis.sleeves.base.RegimeBands` match.
3. Calls ``scan(market_state)`` on each applicable sleeve.
4. Collects the resulting candidates, re-ranks them across sleeves.

This module owns step 2 + 3 + 4. The agent owns step 1 (Redis +
regime_update consumer) and the persistence/publish path that sits
beside step 4.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping

from optionsr_hypothesis.candidates import Candidate
from optionsr_hypothesis.sleeves import all_scanners
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    SleeveResearchRequest,
    SleeveScanner,
    is_active,
)

logger = logging.getLogger(__name__)


class Dispatcher:
    """Routes a :class:`MarketState` to the applicable sleeve scanners.

    Args:
        scanners: Optional override of the scanner registry. Defaults to
            :func:`hypothesis.sleeves.all_scanners`.
        per_sleeve_max_candidates: Hard ceiling on candidates emitted by
            a single sleeve per scan tick. The dispatcher truncates to
            this and logs a WARN if a scanner overshoots.
        sleeve_status: Optional mapping ``sleeve_id → "active" |
            "paused" | "retired"``. ``"paused"`` and ``"retired"``
            sleeves are skipped regardless of regime match.
    """

    def __init__(
        self,
        scanners: Mapping[str, SleeveScanner] | None = None,
        per_sleeve_max_candidates: int = 25,
        sleeve_status: Mapping[str, str] | None = None,
    ) -> None:
        self._scanners: dict[str, SleeveScanner] = dict(scanners or all_scanners())
        self._per_sleeve_max = per_sleeve_max_candidates
        self._sleeve_status: dict[str, str] = dict(sleeve_status or {})

    # ------------------------------------------------------------------
    # Registry helpers
    # ------------------------------------------------------------------

    @property
    def scanners(self) -> Mapping[str, SleeveScanner]:
        """Read-only view of registered scanners."""
        return self._scanners

    def set_sleeve_status(self, sleeve_id: str, status: str) -> None:
        """Mark a sleeve as ``active``, ``paused``, or ``retired``."""
        if status not in {"active", "paused", "retired"}:
            raise ValueError(f"unknown sleeve status: {status}")
        self._sleeve_status[sleeve_id] = status

    def is_sleeve_enabled(self, sleeve_id: str) -> bool:
        """Return True iff the sleeve is not paused/retired."""
        return self._sleeve_status.get(sleeve_id, "active") == "active"

    # ------------------------------------------------------------------
    # Core dispatch
    # ------------------------------------------------------------------

    def applicable(self, state: MarketState) -> list[SleeveScanner]:
        """Return the ordered list of scanners active for *state*'s regime."""
        out: list[SleeveScanner] = []
        for sid, scanner in self._scanners.items():
            if not self.is_sleeve_enabled(sid):
                continue
            if not scanner.applicable_regimes:
                continue
            if not is_active(scanner, state.regime):
                continue
            out.append(scanner)
        # Stable order: sort by sleeve_id so replay is deterministic.
        out.sort(key=lambda s: s.id)
        return out

    def dispatch(
        self,
        state: MarketState,
    ) -> tuple[list[Candidate], list[SleeveResearchRequest]]:
        """Run every applicable scanner against *state*.

        Returns a 2-tuple of:

        - candidates: re-ranked across sleeves (1-based, highest EV first).
        - research_requests: collected from every applicable scanner.

        Truncation behaviour: a sleeve that emits more than
        ``per_sleeve_max_candidates`` is truncated to that ceiling and a
        WARN is logged.
        """
        all_candidates: list[Candidate] = []
        all_requests: list[SleeveResearchRequest] = []

        for scanner in self.applicable(state):
            try:
                result = scanner.scan(state)
            except Exception as exc:
                logger.error(
                    "sleeve_scanner_failed",
                    extra={"sleeve_id": scanner.id, "error": str(exc)},
                )
                continue
            cands = list(result.candidates)
            if len(cands) > self._per_sleeve_max:
                logger.warning(
                    "sleeve_emitted_more_than_max",
                    extra={
                        "sleeve_id": scanner.id,
                        "emitted": len(cands),
                        "max": self._per_sleeve_max,
                    },
                )
                cands = cands[: self._per_sleeve_max]
            for cand in cands:
                if cand.sleeve_id != scanner.id:
                    logger.warning(
                        "sleeve_emitted_foreign_candidate",
                        extra={
                            "scanner_id": scanner.id,
                            "candidate_sleeve_id": cand.sleeve_id,
                        },
                    )
                    continue
                all_candidates.append(cand)
            all_requests.extend(result.research_requests)

        # Re-rank globally by ev/p_win composite (descending). Stable sort
        # so per-sleeve order is preserved within ties.
        all_candidates.sort(key=_rank_score, reverse=True)
        for new_rank, cand in enumerate(all_candidates, start=1):
            # Candidate is a regular (non-frozen) Pydantic model.
            cand.rank = new_rank

        return all_candidates, all_requests


def _rank_score(cand: Candidate) -> tuple[float, float]:
    """Composite ranking: (ev_per_dollar, p_win_base) descending."""
    try:
        ev = float(cand.expected_ev_per_dollar)
    except (TypeError, ValueError):
        ev = 0.0
    try:
        p = float(cand.p_win_base)
    except (TypeError, ValueError):
        p = 0.0
    return (ev, p)


def collect_universe(scanners: Iterable[SleeveScanner]) -> list[str]:
    """Aggregate the IDs of *scanners* in stable order (helper for logs)."""
    return sorted(s.id for s in scanners)


__all__ = ["Dispatcher", "collect_universe"]
