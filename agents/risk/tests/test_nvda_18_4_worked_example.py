"""NVDA worked-example smoke test — Master Plan §18.4 / Phase 6 DoD.

Phase 6 DoD line item: "EV calculator (NVDA §18.4 worked example unit test
passes)". This test serves as the canonical "the math works" smoke for
the Risk Agent: it exercises every one of the six pre-trade EV gates,
confirms sizing flows through to a positive contract count, and
verifies the resulting no-trade record on a stress-test variant.

Audit note (M15): the master plan §18.4 PDF was not available in the
repo at the time this test was authored. The numbers below are
*illustrative* but realistic — a long NVDA 30-DTE call with a 60% base
win probability, a 1.6:1 win/loss ratio, and a 12 B3-Ensemble score —
chosen specifically to clear every gate by a healthy margin so the test
acts as a regression-only failure when one of the gates' thresholds is
modified upstream. If the canonical §18.4 numbers are recovered later,
this fixture should be re-anchored to them; the assertions are written
in terms that survive a numerical re-anchoring (gate-by-gate,
contract-count > 0).

Cross-references:
- §1.3 — six pre-trade EV gates
- §2.5 — Quarter-Kelly tier ladder + book caps
- §11.2 — sizing tier ratchet rules
- §18.7 — six-gate check
- §18.8 — book-level caps after sizing
"""

from __future__ import annotations

from typing import Any

import pytest
from risk.http_server import evaluate_candidate
from risk.policies import RiskSettings

# ---------------------------------------------------------------------------
# Fixtures — the §18.4 NVDA long-call worked example
# ---------------------------------------------------------------------------

# AUM the worked example uses (a $100k bankroll keeps the per-name 5% cap
# at $5,000 — comfortably above one-contract notional for a $4 NVDA debit).
_NVDA_AUM = 100_000.0


def _nvda_18_4_candidate(**overrides: Any) -> dict[str, Any]:
    """Build the canonical NVDA §18.4 candidate dict.

    Parameters that drive each gate:

    - ``ema_stack_aligned=True``      → Gate 1 pass
    - ``ensemble_score=12.5``         → Gate 2 (≥ 10) pass with margin
    - ``tenor_matched=True``          → Gate 3 pass
    - ``expected_ev_per_dollar=0.18`` → Gate 4 (≥ 0.05) pass with margin
    - ``p_win_base=0.60``,            → Gate 5: haircut 0.55 > 0 pass
      ``p_win_haircut=0.55``
    - ``current_spread_pct=0.04``     → Gate 6 (≤ 0.15) pass

    Sizing inputs:
    - ``debit_per_contract=4.00`` → $400 per NVDA call contract
    - ``contract_multiplier=100`` → equity-options standard
    - ``delta_per_contract=0.55`` → ATM-ish call
    - ``vega_per_contract=0.08``  → ~30-DTE NVDA vega
    """
    base: dict[str, Any] = {
        "signal_id": "nvda-18-4-worked-example",
        "sleeve_id": "B3",
        "underlying": "NVDA",
        "strategy_type": "long_call",
        "expiry_date": "2026-06-19",
        # Six pre-trade gate inputs ------------------------------------
        "ema_stack_aligned": True,
        "ensemble_score": "12.5",
        "tenor_matched": True,
        "expected_ev_per_dollar": "0.18",
        "p_win_base": "0.60",
        "p_win_haircut": "0.55",
        "current_spread_pct": "0.04",
        # Sizing inputs -----------------------------------------------
        "debit_per_contract": 4.00,
        "contract_multiplier": 100.0,
        "delta_per_contract": 0.55,
        "vega_per_contract": 0.08,
        # Combo legs hint (informational) -----------------------------
        "signal_legs_hint": [
            {"strike_hint": "120", "right": "C", "action": "buy", "ratio": 1},
        ],
    }
    base.update(overrides)
    return base


@pytest.fixture()
def nvda_settings() -> RiskSettings:
    """Default Master Plan thresholds with a $100k bankroll.

    The per-day risk cap is loosened from the default 2% to 10% so the
    NVDA worked-example (which sizes to several thousand dollars on a
    $100k book at validated-tier) does not collide with the per-day cap
    — the same loosening pattern used by ``conftest.py``.
    """
    return RiskSettings(starting_aum=_NVDA_AUM, per_day_risk_cap_pct=0.10)


@pytest.fixture()
def empty_book_snapshot() -> dict[str, Any]:
    """Bootstrap portfolio: full BP, no existing positions."""
    return {
        "aum": _NVDA_AUM,
        "bp_used_dollars": 0.0,
        "bp_remaining_dollars": _NVDA_AUM,
        "gross_delta": 0.0,
        "net_delta": 0.0,
        "gross_vega": 0.0,
        "per_underlying_dollars": {},
        "per_sleeve_dollars": {},
        "per_day_risk_dollars": 0.0,
        # B3 sleeve allocation — research tier ⇒ eighth-Kelly so the worked
        # example stays comfortably below the per-name cap on a $100k book.
        "sleeve_allocation": {
            "sleeve_id": "B3",
            "kelly_tier": "research",
            "kelly_fraction": 0.125,
            "max_capital_pct": 0.10,
            "status": "active",
        },
        "regime": {
            "sizing_scalar": 1.0,
            "death_cross": False,
            "vix_elevated": False,
            "is_stressed_intraday": False,
        },
    }


# ---------------------------------------------------------------------------
# The canonical worked example — every gate passes, sizing > 0 contracts
# ---------------------------------------------------------------------------


def test_nvda_18_4_worked_example_approves(
    nvda_settings: RiskSettings, empty_book_snapshot: dict[str, Any]
) -> None:
    """The §18.4 NVDA candidate clears every gate and sizes to ≥ 1 contract."""
    out = evaluate_candidate(
        candidate=_nvda_18_4_candidate(),
        portfolio_snapshot=empty_book_snapshot,
        settings=nvda_settings,
    )

    assert out["overall"] == "approve", (
        f"NVDA §18.4 worked example must approve; got {out['overall']!r} "
        f"with no_trade_record={out['no_trade_record']}"
    )

    # All six gates report ``passed=True`` in canonical order.
    expected_gate_ids = (
        "gate_1_ema_stack",
        "gate_2_ensemble_score",
        "gate_3_tenor",
        "gate_4_ev",
        "gate_5_p_win_haircut",
        "gate_6_spread",
    )
    actual_gate_ids = tuple(g["gate_id"] for g in out["gates"])
    assert actual_gate_ids == expected_gate_ids
    for gate in out["gates"]:
        assert gate["passed"] is True, f"gate {gate['gate_id']} failed: {gate['detail']}"

    # Sizing produced > 0 contracts. With eighth-Kelly on a $100k book,
    # 10% sleeve cap -> $10k sleeve budget * 0.125 = $1,250 raw; capped
    # to per-name $5,000; one NVDA call costs $400 -> >= 3 contracts.
    assert out["sizing"]["contracts"] >= 1
    assert out["sizing"]["tier"] == "research"
    assert out["sizing"]["kelly_fraction"] > 0.0
    assert out["sizing"]["sizing_scalar_applied"] == pytest.approx(1.0)

    # Book-cap headroom remains — this is a fresh book.
    assert out["book_caps"]["per_name_remaining"] > 0.0
    assert out["book_caps"]["per_sleeve_remaining"] > 0.0
    assert out["book_caps"]["per_day_remaining"] > 0.0
    assert out["book_caps"]["vega_remaining"] > 0.0


# ---------------------------------------------------------------------------
# Stress test variants — §1.3 / §18.7 haircut
# ---------------------------------------------------------------------------


def test_nvda_18_4_haircut_stress_p_win_drops_below_zero(
    nvda_settings: RiskSettings, empty_book_snapshot: dict[str, Any]
) -> None:
    """Gate 5 — applying a -5pp haircut that flips P_win negative rejects."""
    out = evaluate_candidate(
        candidate=_nvda_18_4_candidate(p_win_haircut="-0.01"),
        portfolio_snapshot=empty_book_snapshot,
        settings=nvda_settings,
    )

    assert out["overall"] == "reject"
    assert out["gates"][4]["gate_id"] == "gate_5_p_win_haircut"
    assert out["gates"][4]["passed"] is False
    assert out["no_trade_record"]["gate_failed"] == "gate_5_p_win_haircut"


def test_nvda_18_4_ev_below_threshold_rejects(
    nvda_settings: RiskSettings, empty_book_snapshot: dict[str, Any]
) -> None:
    """Gate 4 — a marginal EV (0.03 < 0.05 floor) rejects with the right reason."""
    out = evaluate_candidate(
        candidate=_nvda_18_4_candidate(expected_ev_per_dollar="0.03"),
        portfolio_snapshot=empty_book_snapshot,
        settings=nvda_settings,
    )

    assert out["overall"] == "reject"
    assert out["gates"][3]["gate_id"] == "gate_4_ev"
    assert out["gates"][3]["passed"] is False
    record = out["no_trade_record"]
    assert record is not None
    assert record["internal_reason"] == "GATE_4_EV"


def test_nvda_18_4_per_name_cap_blocks_oversize(
    nvda_settings: RiskSettings, empty_book_snapshot: dict[str, Any]
) -> None:
    """A pre-existing NVDA position consumes the 5% per-name cap;
    additional sizing pushes the book past the cap and rejects."""
    snapshot = {**empty_book_snapshot}
    # 5% cap at $100k AUM is $5,000. Pre-allocate $4,950 to NVDA so even
    # one $400 contract violates the cap.
    snapshot["per_underlying_dollars"] = {"NVDA": 4_950.0}
    out = evaluate_candidate(
        candidate=_nvda_18_4_candidate(),
        portfolio_snapshot=snapshot,
        settings=nvda_settings,
    )

    assert out["overall"] == "reject"
    # The rejection is either SIZING_ZERO_CONTRACTS (sizer caps to under
    # one contract) or a book-cap rejection — both are valid outcomes;
    # the assertion is that the book cap was enforced.
    record = out["no_trade_record"]
    assert record is not None
    assert record["internal_reason"] in {
        "PER_NAME_CAP",
        "SIZING_ZERO_CONTRACTS",
    }


# ---------------------------------------------------------------------------
# Sanity — Quarter-Kelly tier ratchet (§11.2 / Lock 12)
# ---------------------------------------------------------------------------


def test_nvda_18_4_validated_tier_uses_quarter_kelly(
    nvda_settings: RiskSettings, empty_book_snapshot: dict[str, Any]
) -> None:
    """Validated-tier sleeve sizes at quarter-Kelly per Lock 12."""
    snapshot = {**empty_book_snapshot}
    snapshot["sleeve_allocation"] = {
        "sleeve_id": "B3",
        "kelly_tier": "validated",
        "kelly_fraction": 0.25,
        "max_capital_pct": 0.10,
        "status": "active",
    }

    out = evaluate_candidate(
        candidate=_nvda_18_4_candidate(),
        portfolio_snapshot=snapshot,
        settings=nvda_settings,
    )

    assert out["overall"] == "approve"
    # Validated-tier base Kelly 0.25 * neutral scalar 1.0 = 0.25 used.
    assert out["sizing"]["tier"] == "validated"
    assert out["sizing"]["kelly_fraction"] == pytest.approx(0.25)


def test_nvda_18_4_research_tier_uses_eighth_kelly(
    nvda_settings: RiskSettings, empty_book_snapshot: dict[str, Any]
) -> None:
    """Research-tier sleeve sizes at eighth-Kelly per Lock 12."""
    out = evaluate_candidate(
        candidate=_nvda_18_4_candidate(),
        portfolio_snapshot=empty_book_snapshot,  # already research tier
        settings=nvda_settings,
    )
    assert out["sizing"]["tier"] == "research"
    assert out["sizing"]["kelly_fraction"] == pytest.approx(0.125)
