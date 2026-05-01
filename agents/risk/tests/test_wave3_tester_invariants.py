"""Wave-3 Tester (Quant-F Risk) — invariants, boundaries, correlation clusters.

Adversarial tests authored independently of the implementation.
Targets:

* Quarter-Kelly sizing invariants (≤ cap, ≥ 0, monotone in EV).
* Concentration boundary (just-under / exactly-at / just-over).
* Correlation cluster: two correlated sleeves at the limit + a third
  candidate in the same cluster — must reject.

These tests **only add** new cases — existing fixtures and sources are
untouched.
"""

from __future__ import annotations

import math
import random

import pytest
from risk.kelly_sizing import (
    RegimeSnapshot,
    SleeveAllocation,
    compute_size,
)
from risk.policies import MAX_KELLY_FRACTION, RejectionReason, RiskSettings
from risk.portfolio_state import PortfolioState
from risk.pre_trade_checks import (
    check_correlation,
    check_per_name_cap,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _alloc(
    *,
    tier: str = "validated",
    cap: float = 0.25,
    sleeve_id: str = "A",
) -> SleeveAllocation:
    return SleeveAllocation(
        sleeve_id=sleeve_id,
        kelly_tier=tier,
        kelly_fraction=0.25,
        max_capital_pct=cap,
        status="active",
    )


# ---------------------------------------------------------------------------
# Property-based invariants (poor-man's hypothesis using a deterministic seed)
# ---------------------------------------------------------------------------


def _random_sizing_inputs(rng: random.Random) -> dict[str, float | str]:
    """Return a dict of plausible sizing inputs."""
    return {
        "candidate_ev": rng.uniform(0.001, 5.0),
        "candidate_p_win": rng.uniform(0.0, 1.0),
        "debit_per_contract": rng.uniform(0.05, 50.0),
        "contract_multiplier": rng.choice([10.0, 100.0, 1000.0]),
        "tier": rng.choice(["research", "validated", "proven", "high_conviction"]),
        "cap_pct": rng.uniform(0.02, 1.0),
        "aum": rng.uniform(1_000.0, 5_000_000.0),
        "sleeve_used": rng.uniform(0.0, 100_000.0),
        "name_used": rng.uniform(0.0, 100_000.0),
        "bp_remaining": rng.uniform(0.0, 5_000_000.0),
        "scalar": rng.uniform(0.0, 5.0),  # Tester knows compute_size will clamp
    }


def test_kelly_invariant_never_exceeds_max_kelly_fraction(
    risk_settings: RiskSettings,
) -> None:
    """For ALL inputs, kelly_fraction_used never exceeds 0.75 (full-Kelly forbidden)."""
    rng = random.Random(42)
    for _ in range(500):
        x = _random_sizing_inputs(rng)
        regime = RegimeSnapshot(sizing_scalar=float(x["scalar"]))
        decision = compute_size(
            candidate_ev=float(x["candidate_ev"]),
            candidate_p_win=float(x["candidate_p_win"]),
            debit_per_contract=float(x["debit_per_contract"]),
            contract_multiplier=float(x["contract_multiplier"]),
            sleeve_alloc=_alloc(tier=str(x["tier"]), cap=float(x["cap_pct"])),
            regime=regime,
            aum=float(x["aum"]),
            sleeve_used_dollars=float(x["sleeve_used"]),
            name_used_dollars=float(x["name_used"]),
            bp_remaining_dollars=float(x["bp_remaining"]),
            settings=risk_settings,
        )
        assert decision.kelly_fraction_used <= MAX_KELLY_FRACTION + 1e-9, (
            f"Kelly fraction {decision.kelly_fraction_used} exceeded {MAX_KELLY_FRACTION} "
            f"for inputs {x}"
        )
        assert decision.kelly_fraction_used >= 0.0


def test_kelly_invariant_contracts_non_negative_and_within_bp(
    risk_settings: RiskSettings,
) -> None:
    """Sized contracts are always >= 0 and notional <= bp_remaining."""
    rng = random.Random(7)
    for _ in range(500):
        x = _random_sizing_inputs(rng)
        regime = RegimeSnapshot(sizing_scalar=float(x["scalar"]))
        decision = compute_size(
            candidate_ev=float(x["candidate_ev"]),
            candidate_p_win=float(x["candidate_p_win"]),
            debit_per_contract=float(x["debit_per_contract"]),
            contract_multiplier=float(x["contract_multiplier"]),
            sleeve_alloc=_alloc(tier=str(x["tier"]), cap=float(x["cap_pct"])),
            regime=regime,
            aum=float(x["aum"]),
            sleeve_used_dollars=float(x["sleeve_used"]),
            name_used_dollars=float(x["name_used"]),
            bp_remaining_dollars=float(x["bp_remaining"]),
            settings=risk_settings,
        )
        assert decision.contracts >= 0
        # Notional cannot exceed the BP we said remained available.
        assert decision.notional_dollars <= float(x["bp_remaining"]) + 1e-6


def test_kelly_invariant_negative_ev_always_zero(
    risk_settings: RiskSettings,
) -> None:
    """EV ≤ 0 → contracts = 0, capped_by='ev_non_positive'."""
    rng = random.Random(9)
    for _ in range(50):
        decision = compute_size(
            candidate_ev=rng.uniform(-10.0, 0.0),
            candidate_p_win=rng.uniform(0.0, 1.0),
            debit_per_contract=rng.uniform(0.1, 5.0),
            contract_multiplier=100.0,
            sleeve_alloc=_alloc(),
            regime=RegimeSnapshot(sizing_scalar=1.0),
            aum=100_000.0,
            sleeve_used_dollars=0.0,
            name_used_dollars=0.0,
            bp_remaining_dollars=100_000.0,
            settings=risk_settings,
        )
        assert decision.contracts == 0
        assert decision.capped_by == "ev_non_positive"


def test_kelly_monotone_non_decreasing_in_aum(risk_settings: RiskSettings) -> None:
    """Holding everything else equal, increasing AUM never *decreases* contracts.

    This catches arithmetic regressions where a cap is mis-derived (e.g. dividing
    by AUM in the wrong place). Note: this is a *non-decreasing* monotonicity —
    the integer floor() can leave it flat.
    """
    base = dict(
        candidate_ev=0.10,
        candidate_p_win=0.55,
        debit_per_contract=1.0,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(tier="validated", cap=0.25),
        regime=RegimeSnapshot(sizing_scalar=1.0),
        sleeve_used_dollars=0.0,
        name_used_dollars=0.0,
        bp_remaining_dollars=10_000_000.0,  # plentiful so AUM drives caps
        settings=risk_settings,
    )
    aums = [10_000.0, 50_000.0, 100_000.0, 500_000.0, 1_000_000.0]
    contracts = [compute_size(aum=a, **base).contracts for a in aums]
    assert contracts == sorted(contracts), (
        f"Sized contracts must be non-decreasing in AUM, got {dict(zip(aums, contracts, strict=False))}"
    )


def test_kelly_invariant_monotone_in_kelly_tier(risk_settings: RiskSettings) -> None:
    """Sized contracts are non-decreasing as the tier moves up the ladder.

    Identical inputs across research → validated → proven → high_conviction
    must monotonically increase (or stay flat at integer boundaries).
    """
    base = dict(
        candidate_ev=0.10,
        candidate_p_win=0.55,
        debit_per_contract=1.0,
        contract_multiplier=100.0,
        regime=RegimeSnapshot(sizing_scalar=1.0),
        aum=10_000_000.0,  # large so name-cap drives, not BP
        sleeve_used_dollars=0.0,
        name_used_dollars=0.0,
        bp_remaining_dollars=10_000_000.0,
        settings=risk_settings,
    )
    tiers = ["research", "validated", "proven", "high_conviction"]
    contracts = [
        compute_size(sleeve_alloc=_alloc(tier=t, cap=1.0), **base).contracts for t in tiers
    ]
    assert contracts == sorted(contracts), (
        f"Sized contracts must be non-decreasing in tier, got {dict(zip(tiers, contracts, strict=False))}"
    )


# ---------------------------------------------------------------------------
# Concentration boundary — just-under / exactly-at / just-over
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("existing_dollars", "proposed_dollars", "expected_pass"),
    [
        # Per-name cap is 5% of AUM = $5,000 on $100k AUM
        # Just-under: total = $4,999.99 < $5,000  →  PASS
        (4_000.0, 999.99, True),
        # Exactly-at: total = $5,000 == $5,000   →  PASS (cap is an upper bound, equality OK)
        (4_000.0, 1_000.0, True),
        # Just-over: total = $5,000.01 > $5,000  →  FAIL
        (4_000.0, 1_000.01, False),
    ],
)
def test_per_name_cap_boundary(
    risk_settings: RiskSettings,
    existing_dollars: float,
    proposed_dollars: float,
    expected_pass: bool,
) -> None:
    """Strict-greater-than: equality is acceptable, by-a-penny over rejects."""
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t",
        signal_id="s",
        sleeve_id="A",
        underlying="AAPL",
        contracts=1,
        cost_basis=existing_dollars,
    )
    result = check_per_name_cap("AAPL", proposed_dollars, p.snapshot(), risk_settings)
    assert result.ok is expected_pass, (
        f"existing={existing_dollars} proposed={proposed_dollars} "
        f"expected_pass={expected_pass} got ok={result.ok} reason={result.reason}"
    )


# ---------------------------------------------------------------------------
# Correlation cluster — two sleeves at the limit, third candidate same cluster
# ---------------------------------------------------------------------------


def test_correlation_cluster_three_names_one_must_reject(
    risk_settings: RiskSettings,
) -> None:
    """Pair (SPY, QQQ) heavily allocated → adding IWM (correlated) must reject.

    Setup:
      * AUM $100k → per-name cap $5k each.
      * SPY committed: $4,500 (above half-cap $2,500).
      * QQQ committed: $4,500 (above half-cap $2,500).
      * Candidate: IWM, rho(IWM,SPY)=0.92, rho(IWM,QQQ)=0.88, both >= 0.85 threshold.
      * Proposed dollars $1,000 — would push combined IWM+SPY over the per-name cap.

    The correlation check must fire on the FIRST correlated overflow and reject.
    """
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s1",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=4_500.0,
    )
    p.reserve_pending(
        trade_id="t2",
        signal_id="s2",
        sleeve_id="B",
        underlying="QQQ",
        contracts=1,
        cost_basis=4_500.0,
    )
    correlations = {
        "IWM": {"SPY": 0.92, "QQQ": 0.88},
    }
    result = check_correlation("IWM", 1_000.0, correlations, p.snapshot(), risk_settings)
    assert not result.ok
    assert result.reason == RejectionReason.CORRELATION_LIMIT


def test_correlation_cluster_below_threshold_passes(
    risk_settings: RiskSettings,
) -> None:
    """Reverse direction: lower the correlation below threshold → pass.

    If correlations are all under 0.85, even a heavy concentrated peer doesn't
    fire the rule. Confirms the gate isn't accidentally over-firing.
    """
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s1",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=4_500.0,
    )
    correlations = {"IWM": {"SPY": 0.50}}  # below 0.85
    result = check_correlation("IWM", 1_000.0, correlations, p.snapshot(), risk_settings)
    assert result.ok


def test_correlation_at_exact_threshold_triggers(risk_settings: RiskSettings) -> None:
    """rho exactly at 0.85 should NOT skip — implementation uses ``>= threshold``.

    Documented invariant: at-the-threshold counts as correlated; this test pins
    that semantic so a future refactor cannot silently weaken it.
    """
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s1",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=4_500.0,
    )
    correlations = {"IWM": {"SPY": 0.85}}  # exactly at threshold
    result = check_correlation("IWM", 1_000.0, correlations, p.snapshot(), risk_settings)
    assert not result.ok
    assert result.reason == RejectionReason.CORRELATION_LIMIT


# ---------------------------------------------------------------------------
# Sanity: floor() always produces an integer; notional is exact multiple
# ---------------------------------------------------------------------------


def test_notional_is_exact_integer_multiple_of_cost_per_contract(
    risk_settings: RiskSettings,
) -> None:
    """Notional dollars equals contracts * (debit * multiplier) exactly."""
    rng = random.Random(123)
    for _ in range(50):
        debit = rng.uniform(0.5, 10.0)
        mult = rng.choice([10.0, 100.0])
        decision = compute_size(
            candidate_ev=0.10,
            candidate_p_win=0.55,
            debit_per_contract=debit,
            contract_multiplier=mult,
            sleeve_alloc=_alloc(tier="validated", cap=1.0),
            regime=RegimeSnapshot(sizing_scalar=1.0),
            aum=100_000.0,
            sleeve_used_dollars=0.0,
            name_used_dollars=0.0,
            bp_remaining_dollars=100_000.0,
            settings=risk_settings,
        )
        cost_per = debit * mult
        # Allow tiny FP slack; the relationship is a hard identity in source.
        assert math.isclose(
            decision.notional_dollars,
            decision.contracts * cost_per,
            rel_tol=1e-9,
            abs_tol=1e-6,
        ), (
            f"notional {decision.notional_dollars} != contracts {decision.contracts} "
            f"x cost_per {cost_per}"
        )
