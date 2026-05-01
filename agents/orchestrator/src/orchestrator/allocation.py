"""AllocationEngine — capital allocation logic for the Orchestrator.

Implements:
1. Quarterly allocation computation from sleeve performance stats.
2. Mid-quarter ratchet evaluation — triggers reallocation when any sleeve's
   EV-per-$ delta crosses ``OrchestratorSettings.ratchet_ev_threshold``.
3. Kelly tier upgrade/downgrade eligibility evaluation.
4. Payload builder for ``allocation_update.v1`` schema.

Design decisions:
- Kelly fractions are decimal strings in the schema (e.g. ``"0.2500"``) to
  preserve precision through JSON and avoid float representation issues.
  We store them as ``float`` internally and format on serialisation.
- AUM is also a decimal string in the schema; we use ``float`` internally.
- The engine is stateless between calls — each ``compute_allocation`` call
  gets the full current state and returns a new allocation.  The agent
  persists the result.
- ``SleeveStats`` is a plain dataclass, not a Pydantic model, because it
  is an internal data structure populated from consumed messages, not an
  external API payload.
"""

from __future__ import annotations

import datetime
import logging
import math
import uuid
from dataclasses import dataclass, field
from typing import Literal

from orchestrator.policies import (
    AUTO_RATCHET_ELIGIBLE,
    KELLY_TIER_FRACTIONS,
    RATCHET_MIN_LIVE_TRADES,
    RATCHET_MIN_SHARPE,
    OrchestratorSettings,
)

logger = logging.getLogger(__name__)

UTC = datetime.UTC

KellyTier = Literal["research", "validated", "proven", "high_conviction"]
SleeveStatus = Literal["active", "paused", "suspended"]


@dataclass
class SleeveStats:
    """Runtime performance statistics for a single sleeve.

    Updated as fill_reports, slippage_reports, and signal_library_updates
    arrive.  Read-only by the allocation engine.

    Attributes:
        sleeve_id: Sleeve identifier (e.g. ``"A"``, ``"B3"``).
        kelly_tier: Current Kelly tier.
        status: Operational status.
        n_live_trades: Cumulative live trade count.
        sharpe_rolling_63d: Rolling 63-day realized Sharpe (or None if < 63d data).
        ev_per_dollar: Latest EV-per-$1 debit from signal library.
        max_dd_pct: Max drawdown over rolling 12 months (fraction).
        realized_compounding_annual: Annualised realized compounding velocity.
        notes: Orchestrator commentary to include in the allocation message.
    """

    sleeve_id: str
    kelly_tier: KellyTier = "research"
    status: SleeveStatus = "active"
    n_live_trades: int = 0
    sharpe_rolling_63d: float | None = None
    ev_per_dollar: float | None = None
    max_dd_pct: float | None = None
    realized_compounding_annual: float | None = None
    notes: str = ""


@dataclass
class AllocationLine:
    """A single sleeve's allocation for an ``allocation_update`` message.

    Attributes:
        sleeve_id: Sleeve identifier.
        kelly_tier: Applicable Kelly tier.
        kelly_fraction: Kelly fraction as float.
        max_capital_pct: Maximum fraction of total capital for this sleeve.
        status: Sleeve operational status.
        notes: Commentary.
    """

    sleeve_id: str
    kelly_tier: KellyTier
    kelly_fraction: float
    max_capital_pct: float
    status: SleeveStatus
    notes: str = ""


@dataclass
class AllocationResult:
    """Output of ``AllocationEngine.compute_allocation``.

    Attributes:
        lines: Per-sleeve allocation lines.
        total_capital: Fund AUM at time of allocation.
        review_quarter: Quarter string e.g. ``"2026Q2"``.
        effective_date: First trading date this allocation is effective.
        ratchet_triggered: True if this was a mid-quarter ratchet (not quarterly).
        trace_id: Trace ID for the outbox message.
    """

    lines: list[AllocationLine]
    total_capital: float
    review_quarter: str
    effective_date: datetime.date
    ratchet_triggered: bool
    trace_id: uuid.UUID = field(default_factory=uuid.uuid4)

    def to_outbox_payload(
        self,
        per_name_cap_pct: float = 0.05,
        per_day_risk_cap_pct: float = 0.02,
        approved_by: str = "orchestrator",
    ) -> dict[str, object]:
        """Serialize to an ``allocation_update.v1`` compliant dict.

        Args:
            per_name_cap_pct: Global per-name concentration cap.
            per_day_risk_cap_pct: Global per-day risk cap.
            approved_by: Approval authority.

        Returns:
            Payload dict conforming to ``allocation_update.v1.json``.
        """
        now_utc = datetime.datetime.now(tz=UTC)
        allocations: list[dict[str, str]] = []
        for line in self.lines:
            entry: dict[str, str] = {
                "sleeve_id": line.sleeve_id,
                "kelly_tier": line.kelly_tier,
                "kelly_fraction": f"{line.kelly_fraction:.4f}",
                "max_capital_pct": f"{line.max_capital_pct:.4f}",
                "status": line.status,
            }
            if line.notes:
                entry["notes"] = line.notes
            allocations.append(entry)

        return {
            "trace_id": str(self.trace_id),
            "schema_version": 1,
            "emitted_at": now_utc.isoformat(),
            "review_quarter": self.review_quarter,
            "effective_date": self.effective_date.isoformat(),
            "total_capital": f"{self.total_capital:.2f}",
            "allocations": allocations,
            "global_per_name_cap_pct": f"{per_name_cap_pct:.4f}",
            "global_per_day_risk_cap_pct": f"{per_day_risk_cap_pct:.4f}",
            "approved_by": approved_by,
        }


def _current_quarter(dt: datetime.date) -> str:
    """Return the ISO quarter string for *dt*, e.g. ``"2026Q2"``.

    Args:
        dt: Reference date.

    Returns:
        Quarter string in the form ``YYYYQN``.
    """
    q = (dt.month - 1) // 3 + 1
    return f"{dt.year}Q{q}"


def _first_day_of_next_quarter(dt: datetime.date) -> datetime.date:
    """Return the first calendar day of the quarter following *dt*.

    Args:
        dt: Reference date.

    Returns:
        First day of the next quarter.
    """
    q = (dt.month - 1) // 3 + 1
    if q == 4:
        return datetime.date(dt.year + 1, 1, 1)
    return datetime.date(dt.year, q * 3 + 1, 1)


class AllocationEngine:
    """Computes capital allocations from sleeve performance stats.

    Attributes:
        _policies: Orchestrator settings.
        _sleeve_ev_prev: Previous EV-per-$ snapshot used for ratchet detection.
    """

    def __init__(self, policies: OrchestratorSettings) -> None:
        """Initialise the allocation engine.

        Args:
            policies: Orchestrator policy settings.
        """
        self._policies = policies
        self._sleeve_ev_prev: dict[str, float] = {}

    def evaluate_ratchet(self, sleeves: list[SleeveStats]) -> bool:
        """Determine if a mid-quarter ratchet reallocation should be triggered.

        A ratchet fires when any sleeve's EV-per-$ has moved by more than
        ``ratchet_ev_threshold`` since the last evaluation.

        Args:
            sleeves: Current sleeve performance stats.

        Returns:
            True if at least one sleeve crossed the ratchet threshold.
        """
        triggered = False
        for s in sleeves:
            if s.ev_per_dollar is None:
                continue
            prev = self._sleeve_ev_prev.get(s.sleeve_id)
            if prev is not None:
                delta = abs(s.ev_per_dollar - prev)
                # FIND-1: Use math.isclose + >= to avoid FP boundary flipping
                threshold = self._policies.ratchet_ev_threshold
                if (
                    math.isclose(delta, threshold, rel_tol=1e-9, abs_tol=1e-12)
                    or delta >= threshold
                ):
                    logger.info(
                        "ratchet_threshold_crossed",
                        extra={
                            "sleeve_id": s.sleeve_id,
                            "ev_prev": prev,
                            "ev_now": s.ev_per_dollar,
                            "delta": delta,
                        },
                    )
                    triggered = True
            # Update snapshot
            self._sleeve_ev_prev[s.sleeve_id] = s.ev_per_dollar
        return triggered

    def compute_allocation(
        self,
        sleeves: list[SleeveStats],
        total_capital: float,
        as_of: datetime.date,
        ratchet_triggered: bool = False,
    ) -> AllocationResult:
        """Compute a full allocation across all sleeves.

        Rules (Master Plan v2 §2.5):
        - Each sleeve starts at its current Kelly tier.
        - Auto-upgrade eligibility: check ratchet thresholds (trade count + Sharpe).
        - Auto-downgrade: if a sleeve is suspended or has no live trades, it
          stays at research tier.
        - Max capital % = 25% per sleeve cap (Master Plan §2.5 concentration limit).
        - Active sleeves in research tier get their research fraction.
        - Paused/suspended sleeves get status=paused/suspended with zero effective
          capital (but are still listed so the Risk Agent knows their state).

        Args:
            sleeves: Current sleeve performance stats.
            total_capital: Fund AUM in USD.
            as_of: Current trading date (used for quarter calculation).
            ratchet_triggered: True if this is a mid-quarter ratchet.

        Returns:
            ``AllocationResult`` with per-sleeve lines.
        """
        lines: list[AllocationLine] = []
        for sleeve in sleeves:
            tier, notes = self._evaluate_tier(sleeve)
            fraction = KELLY_TIER_FRACTIONS[tier]

            # Maximum 25% per sleeve (Master Plan §2.5 concentration limit)
            max_cap = 0.25

            status: SleeveStatus = sleeve.status
            if status == "active" and sleeve.n_live_trades == 0:
                notes = (notes + "; no live trades — staying at research").lstrip("; ")

            lines.append(
                AllocationLine(
                    sleeve_id=sleeve.sleeve_id,
                    kelly_tier=tier,
                    kelly_fraction=fraction,
                    max_capital_pct=max_cap,
                    status=status,
                    notes=notes,
                )
            )

        return AllocationResult(
            lines=lines,
            total_capital=total_capital,
            review_quarter=_current_quarter(as_of),
            effective_date=as_of,
            ratchet_triggered=ratchet_triggered,
        )

    def _evaluate_tier(self, sleeve: SleeveStats) -> tuple[KellyTier, str]:
        """Determine the appropriate Kelly tier for *sleeve*.

        Evaluates auto-upgrade eligibility based on trade count and Sharpe.
        Never auto-upgrades beyond high_conviction.  Suspended sleeves are
        downgraded to research.

        Args:
            sleeve: Current sleeve stats.

        Returns:
            Tuple of (kelly_tier, notes_string).
        """
        current_tier = sleeve.kelly_tier

        if sleeve.status in ("paused", "suspended"):
            return "research", f"auto-demoted: sleeve status={sleeve.status}"

        if current_tier not in AUTO_RATCHET_ELIGIBLE:
            return current_tier, "manual tier — auto-ratchet not eligible"

        # Check upgrade path
        tier_ladder: list[KellyTier] = ["research", "validated", "proven", "high_conviction"]
        current_idx = tier_ladder.index(current_tier)
        next_idx = current_idx + 1
        if next_idx >= len(tier_ladder):
            return current_tier, "at ceiling tier"

        next_tier: KellyTier = tier_ladder[next_idx]

        # Check minimum live trades
        min_trades = RATCHET_MIN_LIVE_TRADES.get(next_tier, 0)
        if sleeve.n_live_trades < min_trades:
            return current_tier, (
                f"upgrade to {next_tier} requires {min_trades} live trades; "
                f"have {sleeve.n_live_trades}"
            )

        # Check minimum Sharpe
        min_sharpe = RATCHET_MIN_SHARPE.get(next_tier, 0.0)
        sharpe = sleeve.sharpe_rolling_63d
        if sharpe is None or sharpe < min_sharpe:
            return current_tier, (
                f"upgrade to {next_tier} requires rolling 63d Sharpe >= {min_sharpe}; "
                f"have {sharpe}"
            )

        logger.info(
            "sleeve_tier_upgraded",
            extra={
                "sleeve_id": sleeve.sleeve_id,
                "from_tier": current_tier,
                "to_tier": next_tier,
                "n_live_trades": sleeve.n_live_trades,
                "sharpe_63d": sharpe,
            },
        )
        return (
            next_tier,
            f"auto-upgraded from {current_tier}: {sleeve.n_live_trades} trades, Sharpe={sharpe:.2f}",
        )
