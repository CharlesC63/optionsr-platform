"""Position caps.

Locked rule 7 hard caps:

* $300 per name (regardless of Kelly)
* 25% per sleeve
* 2% per day
* 1% bankroll per IV-vega point
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PositionCheck:
    """Result of a position-cap check."""

    allowed: bool
    capped_size_usd: float
    reasons: tuple[str, ...]


class PositionCaps:
    """Cap enforcer. Pure function on the proposed size + portfolio context."""

    def __init__(
        self,
        per_name_usd: float = 300.0,
        per_sleeve_pct: float = 0.25,
        per_day_pct: float = 0.02,
        per_iv_vega_pct: float = 0.01,
    ) -> None:
        if per_name_usd <= 0:
            raise ValueError(f"per_name_usd must be > 0, got {per_name_usd}")
        for label, value in (
            ("per_sleeve_pct", per_sleeve_pct),
            ("per_day_pct", per_day_pct),
            ("per_iv_vega_pct", per_iv_vega_pct),
        ):
            if not 0.0 < value <= 1.0:
                raise ValueError(f"{label} must be in (0, 1], got {value}")
        self.per_name_usd = per_name_usd
        self.per_sleeve_pct = per_sleeve_pct
        self.per_day_pct = per_day_pct
        self.per_iv_vega_pct = per_iv_vega_pct

    def check(
        self,
        proposed_size_usd: float,
        equity_usd: float,
        sleeve_exposure_usd: float,
        day_exposure_usd: float,
        position_iv_vega: float,
    ) -> PositionCheck:
        """Apply all caps and return the binding cap.

        Args:
            proposed_size_usd: What Kelly + EV recommended.
            equity_usd: Current account equity.
            sleeve_exposure_usd: Existing exposure in this sleeve.
            day_exposure_usd: Total exposure already opened today.
            position_iv_vega: Sum of IV-vega for the proposed position
                (e.g. portfolio vega in IV points). Use 0 if not vega-bearing.

        Returns:
            PositionCheck with the capped size and the binding reasons.
        """
        if proposed_size_usd < 0 or equity_usd <= 0:
            raise ValueError(
                f"proposed_size_usd must be >= 0 and equity_usd > 0; "
                f"got {proposed_size_usd}, {equity_usd}"
            )

        sleeve_cap = self.per_sleeve_pct * equity_usd - sleeve_exposure_usd
        day_cap = self.per_day_pct * equity_usd - day_exposure_usd
        vega_cap_pct = self.per_iv_vega_pct
        # 1% bankroll per IV-vega point: max position size given vega exposure.
        # If vega is 0, this cap is non-binding (set to a large number).
        if abs(position_iv_vega) > 0:
            vega_cap = (vega_cap_pct * equity_usd) / abs(position_iv_vega)
        else:
            vega_cap = float("inf")

        caps = {
            "per_name": self.per_name_usd,
            "per_sleeve": max(sleeve_cap, 0.0),
            "per_day": max(day_cap, 0.0),
            "per_iv_vega": max(vega_cap, 0.0),
        }

        capped = min(proposed_size_usd, *caps.values())
        capped = max(capped, 0.0)
        reasons = tuple(
            f"{name} cap binding at {value:.2f}"
            for name, value in caps.items()
            if abs(capped - value) < 1e-9 and value < proposed_size_usd
        )
        return PositionCheck(
            allowed=capped > 0.0,
            capped_size_usd=capped,
            reasons=reasons,
        )
