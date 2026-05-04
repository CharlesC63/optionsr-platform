"""Quarter-Kelly tier sizing — Master Plan §2.5 + Lock 12.

A signal that has cleared the six pre-trade EV gates and the book-level
caps still has to be *sized*. Sizing happens in three steps:

1. Resolve the sleeve's tier from the most recent ``allocation_update``
   message. Look up the base Kelly fraction (§2.5 ladder).
2. Apply the regime sizing scalar from ``regime_update``: e.g. ``0.25x``
   on directional engines under a death-cross, ``1.5x`` on premium-selling
   under VIX≥25. Clamp the result to ``RiskSettings.kelly_cap``.
3. Convert the scaled Kelly fraction into a contract count, capped by
   the sleeve's ``max_capital_pct`` (per-sleeve concentration) and the
   book-wide buying-power budget.

This module is intentionally pure: every public function takes simple
numeric inputs and returns ``SizingDecision``. The agent module wires
inputs together. That makes it trivial to unit-test (Quant-F target:
≥ 90% line coverage).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from risk.policies import (
    MAX_KELLY_FRACTION,
    TIER_KELLY_FRACTIONS,
    KellyTier,
    RiskSettings,
)


@dataclass(frozen=True)
class SleeveAllocation:
    """A snapshot of a single sleeve's allocation parameters.

    Built from the most recent ``allocation_update`` message and held in
    memory by :class:`risk.agent.RiskAgent`.

    Attributes:
        sleeve_id: Sleeve identifier e.g. ``"A"``.
        kelly_tier: Sizing tier — research / validated / proven / high_conviction.
        kelly_fraction: Authorised Kelly fraction (already pre-multiplied
            by ``TIER_KELLY_FRACTIONS``). Carried for transparency.
        max_capital_pct: Hard cap on capital deployable to this sleeve as a
            fraction of total AUM.
        status: ``active`` / ``paused`` / ``suspended``.
    """

    sleeve_id: str
    kelly_tier: str
    kelly_fraction: float
    max_capital_pct: float
    status: str = "active"


@dataclass(frozen=True)
class RegimeSnapshot:
    """A snapshot of regime state used by the Risk Agent at sizing time.

    Built from the most recent ``regime_update`` (daily) and overlaid
    with intraday context from ``execution_context_update``.

    Attributes:
        sizing_scalar: The regime-base sizing scalar from regime_update
            (default 1.0 if not set).
        death_cross: 50d SMA below 200d SMA — directional sleeves get
            scaled down to 0.25x.
        vix_elevated: VIX >= 25 at last close — premium sellers scaled to 1.5x.
        is_stressed_intraday: True if Regime flagged the current bar as
            stressed. Risk treats this as a hard reject upstream of sizing
            (gate evaluation), but the sizer still receives the flag in
            case caller wants to size to zero.
    """

    sizing_scalar: float = 1.0
    death_cross: bool = False
    vix_elevated: bool = False
    is_stressed_intraday: bool = False


@dataclass(frozen=True)
class SizingDecision:
    """The output of sizing a candidate.

    Attributes:
        contracts: Integer number of combos to trade. ``0`` means *do not
            trade* — the agent must reject with ``SIZING_ZERO_CONTRACTS``.
        kelly_fraction_used: The Kelly fraction actually applied (post
            tier + regime + cap). Logged on ``trade_approval``.
        sizing_scalar_applied: The regime scalar selected for this trade
            (death-cross 0.25, vix-elevated 1.50, or 1.00 baseline).
        notional_dollars: Approximate notional capital deployed.
        capped_by: Human-readable reason if the size hit a cap, else ``""``.
    """

    contracts: int
    kelly_fraction_used: float
    sizing_scalar_applied: float
    notional_dollars: float
    capped_by: str = ""

    # Trace fields (audit) ---------------------------------------------------
    base_kelly: float = 0.0
    raw_size_dollars: float = 0.0
    sleeve_cap_dollars: float = 0.0
    name_cap_dollars: float = 0.0
    bp_remaining_dollars: float = 0.0
    rationale: list[str] = field(default_factory=list)


def base_kelly_for_tier(tier: str) -> float:
    """Return the base Kelly fraction for a sizing tier.

    Args:
        tier: Tier name (one of :class:`risk.policies.KellyTier`).

    Returns:
        Base Kelly fraction. Unknown tiers fall back to the research tier
        (eighth-Kelly) — never above quarter-Kelly so an unfamiliar status
        cannot accidentally over-size.

    Examples:
        >>> base_kelly_for_tier("validated")
        0.25
        >>> base_kelly_for_tier("unknown")
        0.125
    """
    if tier in TIER_KELLY_FRACTIONS:
        return TIER_KELLY_FRACTIONS[tier]
    return TIER_KELLY_FRACTIONS[KellyTier.research.value]


def regime_scalar_for_sleeve(
    sleeve_id: str,
    regime: RegimeSnapshot,
    settings: RiskSettings,
) -> float:
    """Compute the regime-aware sizing scalar applicable to *sleeve_id*.

    The two locked rules from §2.5:

    - **Death cross** (50d SMA below 200d SMA): directional engines (A, B3, D
      by default) are scaled down to 0.25x.
    - **VIX ≥ 25**: premium-selling engines (MR, QB by default) are scaled
      up to 1.5x.

    If both rules apply, they multiply (a sleeve in both groups is unusual
    but mathematically valid). If neither applies, we use the regime's own
    ``sizing_scalar`` if present, falling back to 1.0.

    Args:
        sleeve_id: Sleeve identifier.
        regime: Current regime snapshot.
        settings: Risk settings (carries the scalar values + sleeve groups).

    Returns:
        Sizing scalar to multiply against the base Kelly fraction.
    """
    scalar = regime.sizing_scalar
    if regime.death_cross and sleeve_id in settings.sleeve_directional_ids:
        scalar = scalar * settings.regime_death_cross_directional_scalar
    if regime.vix_elevated and sleeve_id in settings.sleeve_premium_selling_ids:
        scalar = scalar * settings.regime_vix_elevated_premium_scalar
    # Avoid pathological zero/negative scalars surviving (defence-in-depth)
    return max(scalar, 0.0)


def compute_size(
    *,
    candidate_ev: float,
    candidate_p_win: float,
    debit_per_contract: float,
    contract_multiplier: float,
    sleeve_alloc: SleeveAllocation,
    regime: RegimeSnapshot,
    aum: float,
    sleeve_used_dollars: float,
    name_used_dollars: float,
    bp_remaining_dollars: float,
    settings: RiskSettings,
) -> SizingDecision:
    """Compute the contract count for a candidate.

    Implements the §2.5 Quarter-Kelly tier ladder + regime scalar + caps,
    in this order:

    1. ``base_kelly`` ← :func:`base_kelly_for_tier` (or the value from
       allocation if it overrides — we always *re-derive* from the tier so
       a malformed allocation can't over-size).
    2. ``scalar`` ← :func:`regime_scalar_for_sleeve`.
    3. ``kelly_used`` ← ``min(base_kelly * scalar, settings.kelly_cap)``.
    4. Allocate ``kelly_used * aum * sleeve_alloc.max_capital_pct`` dollars
       to this trade — this is the *raw* size.
    5. Apply caps in turn: sleeve cap, name cap, BP remaining.
    6. Convert dollars → integer contracts via ``floor(dollars /
       (debit * multiplier))``.

    Args:
        candidate_ev: EV per dollar of debit (used as a sanity reweight; if
            EV ≤ 0 we return zero contracts).
        candidate_p_win: Base win probability, used only for tracing.
        debit_per_contract: Net debit per combo (positive number, e.g. 1.25
            for $125 debit per contract on standard equity options).
        contract_multiplier: 100 for equity options, 1000 for index minis,
            10 for some futures. Used to convert per-contract debit to
            dollars.
        sleeve_alloc: Allocation for this candidate's sleeve.
        regime: Regime snapshot at sizing time.
        aum: Total fund AUM in dollars.
        sleeve_used_dollars: Dollars already deployed in this sleeve.
        name_used_dollars: Dollars already deployed in this underlying.
        bp_remaining_dollars: Remaining buying power in dollars.
        settings: Risk settings.

    Returns:
        :class:`SizingDecision`.
    """
    rationale: list[str] = []
    capped_by = ""

    # Defensive: EV sanity check ------------------------------------------------
    if candidate_ev <= 0:
        return SizingDecision(
            contracts=0,
            kelly_fraction_used=0.0,
            sizing_scalar_applied=0.0,
            notional_dollars=0.0,
            capped_by="ev_non_positive",
            rationale=["candidate_ev <= 0"],
        )

    # Step 1 + 2: Kelly + regime scalar ----------------------------------------
    base_kelly = base_kelly_for_tier(sleeve_alloc.kelly_tier)
    scalar = regime_scalar_for_sleeve(sleeve_alloc.sleeve_id, regime, settings)
    kelly_used = min(base_kelly * scalar, settings.kelly_cap, MAX_KELLY_FRACTION)
    kelly_used = max(kelly_used, 0.0)
    rationale.append(
        f"base_kelly={base_kelly:.4f} scalar={scalar:.4f} -> kelly_used={kelly_used:.4f}"
    )

    # Step 4: raw dollars allocated to this trade ------------------------------
    sleeve_budget_dollars = aum * sleeve_alloc.max_capital_pct
    raw_dollars = kelly_used * sleeve_budget_dollars
    rationale.append(
        f"sleeve_budget_dollars={sleeve_budget_dollars:.2f} raw_dollars={raw_dollars:.2f}"
    )

    # Step 5: caps -------------------------------------------------------------
    name_cap_dollars = max(0.0, aum * settings.per_name_cap_pct - name_used_dollars)
    sleeve_cap_dollars = max(0.0, sleeve_budget_dollars - sleeve_used_dollars)
    cap_dollars = raw_dollars

    if cap_dollars > sleeve_cap_dollars:
        cap_dollars = sleeve_cap_dollars
        capped_by = "sleeve_cap"
    if cap_dollars > name_cap_dollars:
        cap_dollars = name_cap_dollars
        capped_by = "name_cap"
    if cap_dollars > bp_remaining_dollars:
        cap_dollars = bp_remaining_dollars
        capped_by = "bp_remaining"
    if cap_dollars < 0:  # pragma: no cover - defensive: caps are non-negative inputs
        cap_dollars = 0.0
        capped_by = capped_by or "negative_after_caps"
    rationale.append(
        f"name_cap={name_cap_dollars:.2f} sleeve_cap={sleeve_cap_dollars:.2f} "
        f"bp_remaining={bp_remaining_dollars:.2f} -> cap_dollars={cap_dollars:.2f}"
    )

    # Step 6: convert to contracts ---------------------------------------------
    cost_per_contract = debit_per_contract * contract_multiplier
    if cost_per_contract <= 0:
        return SizingDecision(
            contracts=0,
            kelly_fraction_used=kelly_used,
            sizing_scalar_applied=scalar,
            notional_dollars=0.0,
            capped_by="cost_non_positive",
            base_kelly=base_kelly,
            raw_size_dollars=raw_dollars,
            sleeve_cap_dollars=sleeve_cap_dollars,
            name_cap_dollars=name_cap_dollars,
            bp_remaining_dollars=bp_remaining_dollars,
            rationale=[*rationale, "cost_per_contract <= 0"],
        )

    contracts = math.floor(cap_dollars / cost_per_contract)
    notional = float(contracts) * cost_per_contract
    rationale.append(
        f"cost_per_contract={cost_per_contract:.2f} -> contracts={contracts} notional={notional:.2f}"
    )

    return SizingDecision(
        contracts=contracts,
        kelly_fraction_used=kelly_used,
        sizing_scalar_applied=scalar,
        notional_dollars=notional,
        capped_by=capped_by,
        base_kelly=base_kelly,
        raw_size_dollars=raw_dollars,
        sleeve_cap_dollars=sleeve_cap_dollars,
        name_cap_dollars=name_cap_dollars,
        bp_remaining_dollars=bp_remaining_dollars,
        rationale=rationale,
    )


def kelly_fraction_str(value: float) -> str:
    """Format a Kelly fraction for the wire schema (``^0\\.[0-9]{2,4}$``).

    The schema rejects values like ``"1.0000"`` so we clamp to ``0.9999``.
    """
    clamped = min(max(value, 0.0), 0.9999)
    return f"{clamped:.4f}"


def sizing_scalar_str(value: float) -> str:
    """Format a sizing scalar for the wire schema (``^[0-9]+\\.[0-9]{2,4}$``)."""
    return f"{max(value, 0.0):.4f}"
