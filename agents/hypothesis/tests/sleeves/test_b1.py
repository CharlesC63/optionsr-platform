"""Tests for ``optionsr_hypothesis.sleeves.b1`` — Sleeve B1 (Dip-Buy in Uptrend).

The Sleeve Research Plan §1.2 specifies:

- A multi-lookback pullback ensemble gate (bottom 15th percentile)
- Hard pre-conditions: EMA stack aligned, momentum decelerating, volume
  ≥ 80 % of 20-day avg, ATR-z ≤ 1.0, no earnings inside 10 days
- Quarter-Kelly cap on per-name sizing (§1.2.9 launch tier)
- Regime gating: bull / strong_up trend x low/normal vol x neutral/expanding
  breadth x positive GEX
- Tenor 21-45 DTE, structure long ATM call or tight debit vertical
- Optional research request when an unusual setup is detected and the
  pullback percentile feed is missing

Each spec line maps to one or more tests below.
"""

from __future__ import annotations

import datetime
import re
import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from optionsr_hypothesis.candidates import Candidate, LegHint
from optionsr_hypothesis.sleeves import b1 as b1_mod
from optionsr_hypothesis.sleeves.b1 import (
    ATR_Z_MAX,
    EARNINGS_BLACKOUT_DAYS,
    PULLBACK_PERCENTILE_GATE,
    QUARTER_KELLY,
    SCANNER,
    VOLUME_RATIO_MIN,
    SleeveB1,
)
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanner,
    SleeveScanResult,
    bands_match,
    is_active,
)

UTC = datetime.UTC

DECIMAL_PAT = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
PROB_PAT = re.compile(r"^0\.[0-9]{2,4}$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state(
    *,
    universe: tuple[str, ...] = ("SPY",),
    trend: str = "bull",
    vol_level: str = "normal",
    breadth: str = "expanding",
    gex: str = "positive",
    features: Mapping[str, Mapping[str, Any]] | None = None,
    aum: float = 100_000.0,
) -> MarketState:
    """Build a MarketState with a B1-activating regime by default."""
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol_level, breadth=breadth, gex=gex),
        aum=aum,
        features=features or {},
    )


def _passing_features(**overrides: Any) -> dict[str, Any]:
    """Feature dict that passes every B1 hard gate."""
    base: dict[str, Any] = {
        "ema_stack_aligned": True,
        "b1_pullback_percentile": 0.10,  # bottom-decile pullback
        "momentum_decelerating": True,
        "volume_ratio_20d": 1.10,  # confirmed volume
        "atr_z": 0.5,
        "days_to_earnings": 30,
        "ensemble_score": 12.0,
        "ev_per_dollar": 0.10,
        "p_win_base": 0.62,
        "delta": 0.45,
        "vega": 0.05,
        "spread_pct": 0.04,
        "debit": 1.50,
        "kelly_fraction": 0.20,
        "expected_mid": 1.50,
        "n_live_trades": 50,
        "uw_filters_passed": True,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. Identity + protocol
# ---------------------------------------------------------------------------


def test_scanner_singleton_id_is_b1() -> None:
    assert SCANNER.id == "B1"


def test_scanner_conforms_to_protocol() -> None:
    assert isinstance(SCANNER, SleeveScanner)


def test_sleeveb1_dataclass_is_frozen() -> None:
    """SleeveB1 must be a frozen dataclass - replays depend on immutability."""
    import dataclasses

    instance = SleeveB1()
    with pytest.raises(dataclasses.FrozenInstanceError):
        instance.id = "Z"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 2. Regime gating (plan §5.1)
# ---------------------------------------------------------------------------


def test_applicable_regimes_cover_bull_and_strong_up() -> None:
    bands = SCANNER.applicable_regimes
    trends = {b.trend for b in bands}
    assert trends == {"bull", "strong_up"}


def test_applicable_regimes_only_positive_gex() -> None:
    bands = SCANNER.applicable_regimes
    assert {b.gex for b in bands} == {"positive"}


def test_applicable_regimes_exclude_elevated_vol() -> None:
    bands = SCANNER.applicable_regimes
    assert all(b.vol_level in {"low", "normal"} for b in bands)


def test_is_active_in_bull_normal_expanding_positive() -> None:
    current = RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="positive")
    assert is_active(SCANNER, current)


def test_is_inactive_when_gex_negative() -> None:
    current = RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="negative")
    assert not is_active(SCANNER, current)


def test_is_inactive_in_bear_trend() -> None:
    current = RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="positive")
    assert not is_active(SCANNER, current)


def test_is_inactive_in_extreme_vol() -> None:
    current = RegimeBands(trend="bull", vol_level="extreme", breadth="expanding", gex="positive")
    assert not is_active(SCANNER, current)


# ---------------------------------------------------------------------------
# 3. Hard pre-conditions (plan §1.2.3)
# ---------------------------------------------------------------------------


def test_passing_features_emits_one_candidate() -> None:
    state = _state(features={"SPY": _passing_features()})
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].sleeve_id == "B1"
    assert result.candidates[0].underlying == "SPY"


def test_ema_stack_broken_blocks_entry() -> None:
    feats = _passing_features(ema_stack_aligned=False)
    state = _state(features={"SPY": feats})
    assert SCANNER.scan(state).candidates == ()


def test_pullback_above_threshold_blocks_entry() -> None:
    """A pullback percentile above the 15th-percentile gate must block."""
    feats = _passing_features(b1_pullback_percentile=PULLBACK_PERCENTILE_GATE + 0.01)
    state = _state(features={"SPY": feats})
    assert SCANNER.scan(state).candidates == ()


def test_pullback_at_exact_threshold_passes() -> None:
    """The plan says ≤ 15th percentile; equality must pass."""
    feats = _passing_features(b1_pullback_percentile=PULLBACK_PERCENTILE_GATE)
    state = _state(features={"SPY": feats})
    assert len(SCANNER.scan(state).candidates) == 1


def test_momentum_accelerating_down_blocks_entry() -> None:
    feats = _passing_features(momentum_decelerating=False)
    state = _state(features={"SPY": feats})
    assert SCANNER.scan(state).candidates == ()


def test_volume_below_floor_blocks_entry() -> None:
    feats = _passing_features(volume_ratio_20d=VOLUME_RATIO_MIN - 0.01)
    state = _state(features={"SPY": feats})
    assert SCANNER.scan(state).candidates == ()


def test_atr_z_above_ceiling_blocks_entry() -> None:
    feats = _passing_features(atr_z=ATR_Z_MAX + 0.01)
    state = _state(features={"SPY": feats})
    assert SCANNER.scan(state).candidates == ()


def test_earnings_inside_blackout_blocks_entry() -> None:
    feats = _passing_features(days_to_earnings=EARNINGS_BLACKOUT_DAYS - 1)
    state = _state(features={"SPY": feats})
    assert SCANNER.scan(state).candidates == ()


def test_missing_optional_features_still_emits() -> None:
    """volume / atr_z / earnings are all optional in the feature dict."""
    feats = {
        "ema_stack_aligned": True,
        "b1_pullback_percentile": 0.05,
        "momentum_decelerating": True,
        "ensemble_score": 11.0,
        "ev_per_dollar": 0.07,
        "p_win_base": 0.58,
        "delta": 0.42,
        "vega": 0.05,
        "spread_pct": 0.05,
        "debit": 1.30,
        "kelly_fraction": 0.18,
        "expected_mid": 1.30,
    }
    state = _state(features={"SPY": feats})
    assert len(SCANNER.scan(state).candidates) == 1


# ---------------------------------------------------------------------------
# 4. Quarter-Kelly cap (plan §1.2.9)
# ---------------------------------------------------------------------------


def test_kelly_capped_at_quarter() -> None:
    feats = _passing_features(kelly_fraction=0.80)
    state = _state(features={"SPY": feats})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.kelly_fraction is not None
    assert float(cand.kelly_fraction) == pytest.approx(QUARTER_KELLY)


def test_kelly_below_cap_passes_through() -> None:
    feats = _passing_features(kelly_fraction=0.10)
    state = _state(features={"SPY": feats})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.kelly_fraction is not None
    assert float(cand.kelly_fraction) == pytest.approx(0.10)


def test_negative_kelly_floored_to_zero() -> None:
    feats = _passing_features(kelly_fraction=-0.30)
    state = _state(features={"SPY": feats})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.kelly_fraction is not None
    assert float(cand.kelly_fraction) == pytest.approx(0.0)


def test_missing_kelly_defaults_to_quarter() -> None:
    feats = _passing_features()
    feats.pop("kelly_fraction")
    state = _state(features={"SPY": feats})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.kelly_fraction is not None
    assert float(cand.kelly_fraction) == pytest.approx(QUARTER_KELLY)


# ---------------------------------------------------------------------------
# 5. Tenor + structure (plan §1.2.4)
# ---------------------------------------------------------------------------


def test_default_target_dte_is_30() -> None:
    state = _state(features={"SPY": _passing_features()})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.target_dte == 30


def test_target_dte_clamped_to_21_45_range() -> None:
    state_low = _state(features={"SPY": _passing_features(target_dte=10)})
    state_high = _state(features={"SPY": _passing_features(target_dte=120)})
    assert SCANNER.scan(state_low).candidates[0].target_dte == 21
    assert SCANNER.scan(state_high).candidates[0].target_dte == 45


def test_default_structure_is_debit_spread() -> None:
    state = _state(features={"SPY": _passing_features()})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.strategy_type == "debit_spread"
    assert cand.signal_legs_hint is not None
    assert len(cand.signal_legs_hint) == 2


def test_long_call_structure_when_requested() -> None:
    feats = _passing_features(preferred_structure="long_call")
    state = _state(features={"SPY": feats})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.strategy_type == "long_call"
    assert cand.signal_legs_hint is not None
    assert len(cand.signal_legs_hint) == 1
    leg = cand.signal_legs_hint[0]
    assert isinstance(leg, LegHint)
    assert leg.right == "C"
    assert leg.action == "buy"


# ---------------------------------------------------------------------------
# 6. Candidate field shape (v2 schema)
# ---------------------------------------------------------------------------


def test_candidate_carries_full_v2_fields() -> None:
    state = _state(features={"SPY": _passing_features()})
    cand: Candidate = SCANNER.scan(state).candidates[0]
    assert cand.delta_per_contract is not None
    assert cand.vega_per_contract is not None
    assert cand.bid_ask_spread_pct is not None
    assert cand.debit_per_contract is not None
    assert cand.contract_multiplier == 100
    assert cand.ema_stack_aligned is True
    assert cand.tenor_matched is True
    assert cand.uw_filters_passed is True
    assert cand.expected_mid is not None
    assert cand.n_live_trades == 50


def test_candidate_decimal_strings_match_schema_pattern() -> None:
    state = _state(features={"SPY": _passing_features()})
    cand = SCANNER.scan(state).candidates[0]
    assert DECIMAL_PAT.match(cand.expected_ev_per_dollar)
    assert PROB_PAT.match(cand.p_win_base)
    assert DECIMAL_PAT.match(cand.ensemble_score)
    assert cand.delta_per_contract is not None
    assert DECIMAL_PAT.match(cand.delta_per_contract)
    assert cand.vega_per_contract is not None
    assert DECIMAL_PAT.match(cand.vega_per_contract)
    assert cand.kelly_fraction is not None
    assert DECIMAL_PAT.match(cand.kelly_fraction)


def test_candidate_to_wire_strips_internal_fields() -> None:
    state = _state(features={"SPY": _passing_features()})
    cand = SCANNER.scan(state).candidates[0]
    wire = cand.to_wire()
    # internal-only fields must NOT appear on the wire
    assert "trade_id" not in wire
    assert "kelly_fraction" not in wire
    assert "expected_mid" not in wire
    assert "n_live_trades" not in wire
    # v2 shape
    assert wire["sleeve_id"] == "B1"
    assert wire["target_dte"] == 30
    assert "delta_per_contract" in wire


def test_candidate_signal_id_namespaces_b1() -> None:
    state = _state(universe=("AAPL",), features={"AAPL": _passing_features()})
    cand = SCANNER.scan(state).candidates[0]
    assert cand.signal_id == "b1-pullback-aapl"


# ---------------------------------------------------------------------------
# 7. Determinism + multi-symbol ranking
# ---------------------------------------------------------------------------


def test_repeat_invocation_same_trade_ids() -> None:
    state = _state(features={"SPY": _passing_features()})
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]


def test_multi_symbol_universe_ranks_by_score() -> None:
    feats_a = _passing_features(ensemble_score=14.0, ev_per_dollar=0.15)
    feats_b = _passing_features(ensemble_score=11.0, ev_per_dollar=0.07)
    feats_c = _passing_features(ensemble_score=9.5, ev_per_dollar=0.05)
    state = _state(
        universe=("AAA", "BBB", "CCC"),
        features={"AAA": feats_b, "BBB": feats_a, "CCC": feats_c},
    )
    cands = SCANNER.scan(state).candidates
    assert [c.underlying for c in cands] == ["BBB", "AAA", "CCC"]
    assert [c.rank for c in cands] == [1, 2, 3]


def test_top_n_truncates_universe() -> None:
    universe = tuple(f"SYM{i}" for i in range(20))
    features = {sym: _passing_features() for sym in universe}
    state = _state(universe=universe, features=features)
    cands = SCANNER.scan(state).candidates
    # default top_n is 5
    assert len(cands) == 5


def test_failed_gates_excluded_passing_kept() -> None:
    feats_pass = _passing_features()
    feats_fail = _passing_features(ema_stack_aligned=False)
    state = _state(
        universe=("PASS", "FAIL"),
        features={"PASS": feats_pass, "FAIL": feats_fail},
    )
    cands = SCANNER.scan(state).candidates
    assert {c.underlying for c in cands} == {"PASS"}


def test_empty_universe_emits_nothing() -> None:
    state = _state(universe=())
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


# ---------------------------------------------------------------------------
# 8. Scan result envelope + research-request emission (plan §1.2.5/§1.2.8)
# ---------------------------------------------------------------------------


def test_scan_returns_sleeve_scan_result_type() -> None:
    state = _state(features={"SPY": _passing_features()})
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)


def test_research_request_fired_when_percentile_missing_and_score_high() -> None:
    feats = _passing_features(ensemble_score=14.5)
    feats.pop("b1_pullback_percentile")
    state = _state(features={"SPY": feats})
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert len(result.research_requests) == 1
    req = result.research_requests[0]
    assert isinstance(req, SleeveResearchRequest)
    assert req.sleeve_id == "B1"
    assert req.scanner_finding_type == "unusual_ensemble_score"
    assert req.suggested_lookbacks == (2, 5, 10, 20)


def test_no_research_request_when_percentile_provided() -> None:
    feats = _passing_features(ensemble_score=14.5)
    state = _state(features={"SPY": feats})
    result = SCANNER.scan(state)
    assert result.research_requests == ()


def test_no_research_request_when_score_normal() -> None:
    feats = _passing_features(ensemble_score=11.0)
    feats.pop("b1_pullback_percentile")
    state = _state(features={"SPY": feats})
    result = SCANNER.scan(state)
    assert result.research_requests == ()


# ---------------------------------------------------------------------------
# 9. trade_id determinism across processes
# ---------------------------------------------------------------------------


def test_trade_id_is_uuid5_namespaced() -> None:
    state = _state(features={"SPY": _passing_features()})
    cand = SCANNER.scan(state).candidates[0]
    assert isinstance(cand.trade_id, uuid.UUID)
    # uuid5 yields version 5 deterministically.
    assert cand.trade_id.version == 5


def test_different_universes_yield_different_trade_ids() -> None:
    spy_state = _state(universe=("SPY",), features={"SPY": _passing_features()})
    qqq_state = _state(universe=("QQQ",), features={"QQQ": _passing_features()})
    spy_cand = SCANNER.scan(spy_state).candidates[0]
    qqq_cand = SCANNER.scan(qqq_state).candidates[0]
    assert spy_cand.trade_id != qqq_cand.trade_id


# ---------------------------------------------------------------------------
# 10. Sanity — all hard-gate failure modes are mutually exclusive of
#     candidate emission
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "override",
    [
        {"ema_stack_aligned": False},
        {"b1_pullback_percentile": 0.40},
        {"momentum_decelerating": False},
        {"volume_ratio_20d": 0.50},
        {"atr_z": 2.5},
        {"days_to_earnings": 3},
    ],
)
def test_each_individual_gate_blocks_emission(override: dict[str, Any]) -> None:
    feats = _passing_features(**override)
    state = _state(features={"SPY": feats})
    assert SCANNER.scan(state).candidates == ()


def test_helper_bands_match_wildcards() -> None:
    """Sanity: positive-GEX wildcard semantics in base.bands_match still work."""
    declared = SCANNER.applicable_regimes[0]
    same = RegimeBands(
        trend=declared.trend,
        vol_level=declared.vol_level,
        breadth=declared.breadth,
        gex=declared.gex,
    )
    assert bands_match(declared, same)


# ---------------------------------------------------------------------------
# 11. Module exports
# ---------------------------------------------------------------------------


def test_module_all_exports_expected_names() -> None:
    expected = {
        "ATR_Z_MAX",
        "DEFAULT_TARGET_DTE",
        "EARNINGS_BLACKOUT_DAYS",
        "PULLBACK_PERCENTILE_GATE",
        "QUARTER_KELLY",
        "SCANNER",
        "SLEEVE_BOOK_SHARE_CAP",
        "VOLUME_RATIO_MIN",
        "SleeveB1",
    }
    assert expected.issubset(set(b1_mod.__all__))
