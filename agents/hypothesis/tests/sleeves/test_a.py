"""Sleeve A -- Trend Continuation (Long) -- fine-tuned scanner tests.

Covers Sleeve Research Plan v1 §1.1 acceptance criteria:

* Regime gating (4 regimes x expected behaviour)
* EMA stack hard gate
* B3-Ensemble ≥ 10 hard gate
* Earnings-window exclusion
* IV-percentile ceiling
* Combo bid/ask spread filter
* Greeks computation correctness (delta + vega)
* Kelly fraction in [0, 0.25] (Quarter-Kelly tier per Lock 12)
* UW filter is honoured (kill-or-pass)
* Determinism (replay produces bit-identical trade_ids)
* Wire payload schema-cleanliness (v2 fields populated)
* Rank ordering by EV per dollar
"""

from __future__ import annotations

import datetime
import itertools
import re
import uuid
from decimal import Decimal

import pytest
from optionsr_hypothesis.candidates import Candidate
from optionsr_hypothesis.sleeves._data import StubDataAdapter
from optionsr_hypothesis.sleeves.a import SCANNER, SleeveA, make_scanner
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    is_active,
)

UTC = datetime.UTC

DECIMAL_RE = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
UNSIGNED_DECIMAL_RE = re.compile(r"^[0-9]+\.[0-9]{2,4}$")
PROBABILITY_RE = re.compile(r"^0\.[0-9]{2,4}$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state(
    *,
    trend: str = "bull",
    vol: str = "normal",
    breadth: str = "expanding",
    gex: str = "neutral",
    universe: tuple[str, ...] = ("SPY",),
    as_of: datetime.datetime | None = None,
) -> MarketState:
    return MarketState(
        as_of=as_of or datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
    )


def _scanner_with(**adapter_kwargs: object) -> SleeveA:
    return make_scanner(data_adapter=StubDataAdapter(**adapter_kwargs))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. Protocol / module exports
# ---------------------------------------------------------------------------


def test_sleeve_a_module_exports_singleton_scanner():
    assert isinstance(SCANNER, SleeveScanner)
    assert SCANNER.id == "A"


def test_sleeve_a_is_a_sleeve_scanner_protocol():
    s = SleeveA()
    assert isinstance(s, SleeveScanner)


# ---------------------------------------------------------------------------
# 2. Regime applicability -- 4 regimes x expected behaviour
# ---------------------------------------------------------------------------


def test_regime_bull_normal_expanding_activates():
    """Bull / normal / expanding → ACTIVE per §5.1."""
    s = SleeveA()
    bands = RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any")
    assert is_active(s, bands)


def test_regime_strong_up_low_expanding_activates():
    """Strong-Up alias also activates the sleeve."""
    s = SleeveA()
    bands = RegimeBands(trend="strong_up", vol_level="low", breadth="expanding", gex="any")
    assert is_active(s, bands)


def test_regime_bear_normal_contracting_does_not_activate():
    """Strong Down / any / any → DORMANT per §5.1."""
    s = SleeveA()
    bands = RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="negative")
    assert not is_active(s, bands)


def test_regime_panic_extreme_does_not_activate():
    """Crash/panic → DORMANT (book allocation 0% per §5.2)."""
    s = SleeveA()
    bands = RegimeBands(trend="bear", vol_level="extreme", breadth="contracting", gex="negative")
    assert not is_active(s, bands)


def test_scan_in_panic_returns_no_candidates_defensively():
    """Even if dispatcher mis-routes, the scanner self-bails on extreme vol."""
    state = _state(vol="extreme", trend="bear", breadth="contracting", gex="negative")
    result = SleeveA().scan(state)
    assert result.candidates == ()


# ---------------------------------------------------------------------------
# 3. EMA stack hard gate (§1.1.3.1)
# ---------------------------------------------------------------------------


def test_ema_stack_misaligned_emits_no_candidate():
    s = _scanner_with(ema_force_aligned=False)
    assert s.scan(_state()).candidates == ()


def test_ema_stack_aligned_passes_first_gate():
    s = _scanner_with(ema_force_aligned=True, earnings_in_days=-1)
    assert len(s.scan(_state()).candidates) >= 1


# ---------------------------------------------------------------------------
# 4. B3-Ensemble ≥ 10 gate (§1.1.3.2)
# ---------------------------------------------------------------------------


def test_b3_ensemble_below_threshold_blocks_emission():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=8.0, earnings_in_days=-1)
    assert s.scan(_state()).candidates == ()


def test_b3_ensemble_at_or_above_threshold_passes_gate():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=10.0, earnings_in_days=-1)
    cands = s.scan(_state()).candidates
    assert len(cands) >= 1
    # Score is round-tripped to a 4-dp decimal string.
    assert UNSIGNED_DECIMAL_RE.match(cands[0].ensemble_score)


# ---------------------------------------------------------------------------
# 5. Earnings filter (§1.1.3.6)
# ---------------------------------------------------------------------------


def test_earnings_inside_window_drops_candidate():
    """Earnings within target_dte must disqualify the setup."""
    s = make_scanner(
        data_adapter=StubDataAdapter(
            ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=20
        ),
        target_dte=35,
    )
    assert s.scan(_state()).candidates == ()


def test_earnings_outside_window_does_not_drop_candidate():
    s = make_scanner(
        data_adapter=StubDataAdapter(
            ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=120
        ),
        target_dte=35,
    )
    assert len(s.scan(_state()).candidates) >= 1


def test_earnings_unknown_treated_as_no_event():
    """When the data source can't tell us, we don't artificially block."""
    s = _scanner_with(
        ema_force_aligned=True,
        ensemble_score_override=12.0,
        earnings_in_days=-1,  # sentinel → adapter returns None
    )
    assert len(s.scan(_state()).candidates) >= 1


# ---------------------------------------------------------------------------
# 6. IV-percentile ceiling (§1.1.4 table)
# ---------------------------------------------------------------------------


def test_iv_percentile_above_ceiling_blocks_emission():
    s = _scanner_with(
        ema_force_aligned=True,
        ensemble_score_override=12.0,
        earnings_in_days=-1,
        iv_percentile=85.0,  # above 80 ceiling
    )
    assert s.scan(_state()).candidates == ()


# ---------------------------------------------------------------------------
# 7. Combo bid/ask spread filter (Gate 6)
# ---------------------------------------------------------------------------


def test_wide_spread_rejects_candidate():
    s = make_scanner(
        data_adapter=StubDataAdapter(
            ema_force_aligned=True,
            ensemble_score_override=12.0,
            earnings_in_days=-1,
            spread_pct_override=0.50,  # 50% -- way above 20% reject threshold
        ),
    )
    assert s.scan(_state()).candidates == ()


def test_tight_spread_passes_filter():
    s = _scanner_with(
        ema_force_aligned=True,
        ensemble_score_override=12.0,
        earnings_in_days=-1,
        spread_pct_override=0.05,
    )
    cands = s.scan(_state()).candidates
    assert len(cands) >= 1
    assert Decimal(cands[0].bid_ask_spread_pct or "1.0") <= Decimal("0.20")


# ---------------------------------------------------------------------------
# 8. Greeks correctness -- combo delta + vega = long - short
# ---------------------------------------------------------------------------


def test_combo_delta_is_long_minus_short_call():
    """Default ATM ~50Δ long, ~30Δ short → combo delta ≈ 0.20."""
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert cand.delta_per_contract is not None
    delta = Decimal(cand.delta_per_contract)
    # 0.50 - 0.30 = 0.20 in the stub.
    assert Decimal("0.10") < delta < Decimal("0.30")


def test_combo_vega_is_long_minus_short_call():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert cand.vega_per_contract is not None
    vega = Decimal(cand.vega_per_contract)
    # Long vega > short vega for the same expiry -- combo is positive but small.
    assert Decimal("0.00") <= vega <= Decimal("0.10")


# ---------------------------------------------------------------------------
# 9. Kelly fraction is in [0, 0.25] (Lock 12 Quarter-Kelly cap)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("p_win_overlay", [0.50, 0.60, 0.75, 0.90])
def test_kelly_fraction_capped_at_quarter_kelly(p_win_overlay):
    """Even with stubbed feature lift, kelly_fraction must stay <= 0.25."""
    feats = {"SPY": {"ensemble_score": 25.0, "p_win_base": p_win_overlay}}
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=25.0, earnings_in_days=-1)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("SPY",),
        regime=RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any"),
        aum=100_000.0,
        features=feats,
    )
    cand = s.scan(state).candidates[0]
    assert cand.kelly_fraction is not None
    k = Decimal(cand.kelly_fraction)
    assert Decimal("0.00") <= k <= Decimal("0.25"), f"kelly_fraction {k} out of band"


# ---------------------------------------------------------------------------
# 10. UW filter (kill-or-pass; never trigger)
# ---------------------------------------------------------------------------


def test_uw_filter_kill_blocks_emission():
    s = _scanner_with(
        ema_force_aligned=True,
        ensemble_score_override=12.0,
        earnings_in_days=-1,
        uw_passes=False,
    )
    assert s.scan(_state()).candidates == ()


def test_uw_filter_pass_allows_emission():
    s = _scanner_with(
        ema_force_aligned=True,
        ensemble_score_override=12.0,
        earnings_in_days=-1,
        uw_passes=True,
    )
    cands = s.scan(_state()).candidates
    assert len(cands) >= 1
    assert cands[0].uw_filters_passed is True


# ---------------------------------------------------------------------------
# 11. Determinism
# ---------------------------------------------------------------------------


def test_scan_is_deterministic_on_repeat():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    state = _state()
    a = s.scan(state)
    b = s.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]
    assert [c.expected_ev_per_dollar for c in a.candidates] == [
        c.expected_ev_per_dollar for c in b.candidates
    ]


def test_trade_id_is_uuid5_under_namespace():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert isinstance(cand.trade_id, uuid.UUID)
    assert cand.trade_id.version == 5


# ---------------------------------------------------------------------------
# 12. Schema cleanliness -- every v2 field populated, every decimal valid
# ---------------------------------------------------------------------------


def test_emitted_candidate_has_all_v2_fields_populated():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    # v2 mandatory + per-leg fields
    assert cand.delta_per_contract is not None
    assert cand.vega_per_contract is not None
    assert cand.bid_ask_spread_pct is not None
    assert cand.debit_per_contract is not None
    assert cand.contract_multiplier == 100
    # Internal-only sizing fields (consumed by Risk via separate channel)
    assert cand.expected_mid is not None
    assert cand.kelly_fraction is not None
    assert cand.n_live_trades is not None


def test_emitted_candidate_has_schema_clean_decimals():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert DECIMAL_RE.match(cand.expected_ev_per_dollar)
    assert PROBABILITY_RE.match(cand.p_win_base)
    assert UNSIGNED_DECIMAL_RE.match(cand.ensemble_score)
    assert cand.delta_per_contract and DECIMAL_RE.match(cand.delta_per_contract)
    assert cand.vega_per_contract and DECIMAL_RE.match(cand.vega_per_contract)
    assert cand.bid_ask_spread_pct and UNSIGNED_DECIMAL_RE.match(cand.bid_ask_spread_pct)
    assert cand.kelly_fraction and UNSIGNED_DECIMAL_RE.match(cand.kelly_fraction)


def test_emitted_candidate_to_wire_is_schema_clean():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    wire = cand.to_wire()
    # Wire payload must NOT carry internal fields.
    forbidden = {"trade_id", "kelly_fraction", "expected_mid", "n_live_trades"}
    assert forbidden.isdisjoint(wire.keys())
    # Required v1 fields present.
    for key in (
        "signal_id",
        "sleeve_id",
        "underlying",
        "strategy_type",
        "expected_ev_per_dollar",
        "p_win_base",
        "ensemble_score",
        "rank",
    ):
        assert key in wire


# ---------------------------------------------------------------------------
# 13. Strategy + legs: directional vertical (long ATM call, short OTM call)
# ---------------------------------------------------------------------------


def test_strategy_type_is_debit_spread():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert cand.strategy_type == "debit_spread"


def test_legs_are_long_atm_call_and_short_otm_call():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert cand.signal_legs_hint is not None
    legs = cand.signal_legs_hint
    assert len(legs) == 2
    # Both calls
    assert {leg.right for leg in legs} == {"C"}
    actions = [leg.action for leg in legs]
    assert "buy" in actions and "sell" in actions
    # Short strike strictly above long strike (debit call vertical).
    long_leg = next(leg for leg in legs if leg.action == "buy")
    short_leg = next(leg for leg in legs if leg.action == "sell")
    assert int(short_leg.strike_hint) > int(long_leg.strike_hint)


# ---------------------------------------------------------------------------
# 14. Rank ordering -- best EV per dollar comes first
# ---------------------------------------------------------------------------


def test_multi_symbol_universe_ranks_by_ev_per_dollar():
    """With several symbols all clearing the gates, rank is monotone in EV/dollar."""
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    state = _state(universe=("SPY", "QQQ", "IWM", "AAPL", "MSFT"))
    cands = s.scan(state).candidates
    assert len(cands) >= 2
    # Strictly non-increasing in EV-per-dollar; rank is 1..N.
    evs = [Decimal(c.expected_ev_per_dollar) for c in cands]
    for a, b in itertools.pairwise(evs):
        assert a >= b
    assert [c.rank for c in cands] == list(range(1, len(cands) + 1))


def test_max_candidates_truncation_is_honoured():
    s = make_scanner(
        data_adapter=StubDataAdapter(
            ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1
        ),
        max_candidates=2,
    )
    state = _state(universe=("SPY", "QQQ", "IWM", "AAPL", "MSFT"))
    cands = s.scan(state).candidates
    assert len(cands) == 2


# ---------------------------------------------------------------------------
# 15. Empty universe / regime guard rails
# ---------------------------------------------------------------------------


def test_empty_universe_yields_empty_result():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    state = _state(universe=())
    assert s.scan(state).candidates == ()


def test_returns_typed_candidate_objects():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert isinstance(cand, Candidate)
    assert cand.sleeve_id == "A"


# ---------------------------------------------------------------------------
# 16. p_win_haircut = p_win - 0.05 (Gate-3 style stress test)
# ---------------------------------------------------------------------------


def test_p_win_haircut_is_p_win_minus_5pp():
    s = _scanner_with(ema_force_aligned=True, ensemble_score_override=12.0, earnings_in_days=-1)
    cand = s.scan(_state()).candidates[0]
    assert cand.p_win_haircut is not None
    p = Decimal(cand.p_win_base)
    h = Decimal(cand.p_win_haircut)
    assert abs((p - h) - Decimal("0.05")) < Decimal("0.0001") or h == Decimal("0.0001")
