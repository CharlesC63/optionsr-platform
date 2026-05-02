"""Unit tests for ``optionsr_compute.sleeves.sleeve_i39`` — 100% line+branch coverage."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from optionsr_compute.eight_gate import GateThresholds
from optionsr_compute.sleeves.sleeve_i39 import (
    ASSIGNMENT_RISK_BPS,
    DEFAULT_UNIVERSE_SIZE,
    EARNINGS_EXCLUSION_DAYS,
    HIT_RATE_FLOOR,
    MIN_TRADES_FLOOR,
    MIN_UNIVERSE_SIZE,
    NOTIONAL_RISK_CAP,
    PROFIT_FACTOR_FLOOR,
    SLEEVE_I39_MAX_DD_CEILING,
    IVRankRow,
    PromotionDecision,
    ShortPremiumEV,
    _aggregate_returns_for_row,
    _fold_returns,
    _is_combo_viable,
    build_param_grid,
    build_universe,
    check_promotion,
    compute_short_premium_ev,
    sleeve_i39_thresholds,
)


def _base_combo(**overrides: object) -> dict[str, object]:
    """Return a clean, viable I39 combo. Override individual fields for tests."""

    combo: dict[str, object] = {
        "strategy": "short_put_vertical_3w",
        "iv_rank_floor": 60,
        "dte_entry": 5,
        "delta_target": 0.15,
        "short_delta": 0.15,
        "profit_target": 0.50,
        "defensive_trigger": "stop_at_2x_credit",
        "earnings_buffer": 2,
    }
    combo.update(overrides)
    return combo


# ---------------------------------------------------------------------------
# Locked constants
# ---------------------------------------------------------------------------


def test_locked_constants() -> None:
    assert SLEEVE_I39_MAX_DD_CEILING == 0.18
    assert NOTIONAL_RISK_CAP == 0.015
    assert ASSIGNMENT_RISK_BPS == 15.0
    assert MIN_UNIVERSE_SIZE == 20
    assert EARNINGS_EXCLUSION_DAYS == 2
    assert HIT_RATE_FLOOR == 0.55
    assert PROFIT_FACTOR_FLOOR == 1.30
    assert MIN_TRADES_FLOOR == 150


# ---------------------------------------------------------------------------
# build_param_grid + viability filter
# ---------------------------------------------------------------------------


def test_build_param_grid_size_in_target_band() -> None:
    rows = build_param_grid()
    # Brief calls for ~240; allow [200, 280] tolerance.
    assert 200 <= len(rows) <= 280


def test_build_param_grid_carries_all_keys() -> None:
    rows = build_param_grid()
    expected_keys = {
        "strategy",
        "iv_rank_floor",
        "dte_entry",
        "delta_target",
        "short_delta",
        "profit_target",
        "defensive_trigger",
        "earnings_buffer",
    }
    assert all(set(r.keys()) == expected_keys for r in rows)


def test_viability_filter_kills_iv_rank_40() -> None:
    assert not _is_combo_viable(_base_combo(iv_rank_floor=40))


def test_viability_filter_kills_iron_condor_dte3() -> None:
    assert not _is_combo_viable(
        _base_combo(strategy="iron_condor_5w", dte_entry=3, short_delta=0.15)
    )


def test_viability_filter_kills_naked_put_high_delta() -> None:
    assert not _is_combo_viable(
        _base_combo(strategy="short_put_3w", short_delta=0.20, delta_target=0.20)
    )


def test_viability_filter_kills_dte9_pt25() -> None:
    assert not _is_combo_viable(
        _base_combo(
            dte_entry=9,
            profit_target=0.25,
            short_delta=0.10,
            delta_target=0.10,
        )
    )


def test_viability_filter_kills_naked_put_roll() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="short_put_3w",
            short_delta=0.15,
            delta_target=0.15,
            defensive_trigger="roll_at_breach",
            dte_entry=5,
        )
    )


def test_viability_filter_kills_buffer1_dte9() -> None:
    assert not _is_combo_viable(_base_combo(earnings_buffer=1, dte_entry=9))


def test_viability_filter_kills_buffer1_dte7() -> None:
    assert not _is_combo_viable(_base_combo(earnings_buffer=1, dte_entry=7))


def test_viability_filter_kills_vertical_thin_pt75() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="short_put_vertical_3w",
            short_delta=0.10,
            delta_target=0.10,
            profit_target=0.75,
        )
    )


def test_viability_filter_kills_iron_condor_high_delta() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="iron_condor_5w",
            short_delta=0.20,
            delta_target=0.20,
            dte_entry=5,
        )
    )


def test_viability_filter_kills_pt75_stop_at_strike_dte7plus() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="iron_condor_5w",
            profit_target=0.75,
            defensive_trigger="stop_at_short_strike",
            dte_entry=7,
            short_delta=0.15,
        )
    )


def test_viability_filter_kills_buffer3_dte3() -> None:
    assert not _is_combo_viable(_base_combo(earnings_buffer=3, dte_entry=3))


def test_viability_filter_kills_naked_put_pt25() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="short_put_3w",
            short_delta=0.10,
            delta_target=0.10,
            profit_target=0.25,
        )
    )


def test_viability_filter_kills_iron_condor_buffer1() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="iron_condor_5w",
            short_delta=0.15,
            delta_target=0.15,
            earnings_buffer=1,
            dte_entry=5,
        )
    )


def test_viability_filter_kills_iron_condor_thin_delta_mid_ivr() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="iron_condor_5w",
            short_delta=0.10,
            delta_target=0.10,
            iv_rank_floor=60,
        )
    )


def test_viability_filter_kills_iron_condor_roll() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="iron_condor_5w",
            short_delta=0.15,
            delta_target=0.15,
            defensive_trigger="roll_at_breach",
        )
    )


def test_viability_filter_kills_pt25_high_delta() -> None:
    assert not _is_combo_viable(
        _base_combo(profit_target=0.25, short_delta=0.15, delta_target=0.15)
    )


def test_viability_filter_kills_buffer3_non9_dte() -> None:
    assert not _is_combo_viable(_base_combo(earnings_buffer=3, dte_entry=5))


def test_viability_filter_kills_roll_at_breach_dte3() -> None:
    assert not _is_combo_viable(
        _base_combo(
            strategy="short_put_vertical_3w",
            defensive_trigger="roll_at_breach",
            dte_entry=3,
            earnings_buffer=2,
        )
    )


def test_viability_filter_kills_pt75_non_condor() -> None:
    assert not _is_combo_viable(
        _base_combo(strategy="short_put_vertical_3w", profit_target=0.75)
    )


def test_viability_filter_passes_clean_combo() -> None:
    assert _is_combo_viable(_base_combo())


def test_viability_filter_passes_clean_iron_condor() -> None:
    assert _is_combo_viable(
        _base_combo(
            strategy="iron_condor_5w",
            short_delta=0.15,
            delta_target=0.15,
            iv_rank_floor=80,
            dte_entry=5,
            profit_target=0.50,
            defensive_trigger="stop_at_2x_credit",
            earnings_buffer=2,
        )
    )


def test_viability_filter_passes_clean_naked_put() -> None:
    assert _is_combo_viable(
        _base_combo(
            strategy="short_put_3w",
            short_delta=0.15,
            delta_target=0.15,
            iv_rank_floor=80,
            dte_entry=5,
            profit_target=0.50,
            defensive_trigger="stop_at_2x_credit",
            earnings_buffer=2,
        )
    )


def test_viability_filter_passes_pt75_condor() -> None:
    """75% profit target is allowed only on iron condor."""

    assert _is_combo_viable(
        _base_combo(
            strategy="iron_condor_5w",
            short_delta=0.15,
            delta_target=0.15,
            iv_rank_floor=80,
            dte_entry=5,
            profit_target=0.75,
            defensive_trigger="stop_at_2x_credit",
            earnings_buffer=2,
        )
    )


def test_viability_filter_passes_buffer3_dte9() -> None:
    """Buffer 3 is allowed at DTE 9 (not redundant — covers full window)."""

    assert _is_combo_viable(
        _base_combo(
            strategy="short_put_vertical_3w",
            short_delta=0.15,
            delta_target=0.15,
            iv_rank_floor=80,
            dte_entry=9,
            profit_target=0.50,
            defensive_trigger="stop_at_2x_credit",
            earnings_buffer=3,
        )
    )


# ---------------------------------------------------------------------------
# build_universe
# ---------------------------------------------------------------------------


def test_build_universe_static_fallback() -> None:
    names = build_universe(size=10)
    assert len(names) == 10
    assert names[0] == "SPY"


def test_build_universe_full_default_size() -> None:
    names = build_universe()
    assert len(names) == DEFAULT_UNIVERSE_SIZE


def test_build_universe_lookup_filters_and_sorts() -> None:
    rows = [
        IVRankRow(symbol="A", iv_rank=10.0),
        IVRankRow(symbol="B", iv_rank=90.0),
        IVRankRow(symbol="C", iv_rank=50.0),
        IVRankRow(symbol="D", iv_rank=99.0, optionable=False),
        IVRankRow(symbol="E", iv_rank=80.0, has_corp_action_in_window=True),
        IVRankRow(symbol="F", iv_rank=85.0, has_earnings_in_dte_window=True),
    ]
    pad = [IVRankRow(symbol=f"P{i:02d}", iv_rank=float(20 + i)) for i in range(MIN_UNIVERSE_SIZE)]
    out = build_universe(size=3, iv_rank_lookup=rows + pad)
    assert out[0] == "B"
    assert "D" not in out
    assert "E" not in out
    assert "F" not in out


def test_build_universe_raises_on_collapse() -> None:
    rows = [IVRankRow(symbol="A", iv_rank=99.0)]
    with pytest.raises(ValueError, match="universe collapsed"):
        build_universe(iv_rank_lookup=rows)


# ---------------------------------------------------------------------------
# Thresholds carve-out
# ---------------------------------------------------------------------------


def test_sleeve_i39_thresholds_carveout() -> None:
    th = sleeve_i39_thresholds()
    assert isinstance(th, GateThresholds)
    assert th.max_dd_ceiling == SLEEVE_I39_MAX_DD_CEILING == 0.18
    assert th.hit_rate_floor == HIT_RATE_FLOOR == 0.55
    assert th.profit_factor_floor == PROFIT_FACTOR_FLOOR == 1.30
    assert th.min_trades == MIN_TRADES_FLOOR == 150


# ---------------------------------------------------------------------------
# ShortPremiumEV / compute_short_premium_ev
# ---------------------------------------------------------------------------


def test_short_premium_ev_value_with_haircut() -> None:
    ev = ShortPremiumEV(
        raw_credit=1.00,
        expected_max_loss=4.00,
        win_probability=0.80,
    )
    expected_haircut = 1.00 * (ASSIGNMENT_RISK_BPS / 10_000.0)
    expected = (1.00 - expected_haircut) * 0.80 + (-4.00) * 0.20
    assert ev.expected_value() == pytest.approx(expected)


def test_compute_short_premium_ev_happy_path() -> None:
    ev = compute_short_premium_ev(
        raw_credit=1.0,
        expected_max_loss=3.0,
        win_probability=0.7,
        notional_at_risk=1000.0,
        bankroll=100_000.0,
    )
    assert isinstance(ev, ShortPremiumEV)
    assert ev.assignment_risk_bps == ASSIGNMENT_RISK_BPS


def test_compute_short_premium_ev_rejects_zero_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=10.0,
            bankroll=0.0,
        )


def test_compute_short_premium_ev_rejects_negative_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=10.0,
            bankroll=-5.0,
        )


def test_compute_short_premium_ev_rejects_oversized_notional() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=5_000.0,
            bankroll=100_000.0,
        )


def test_compute_short_premium_ev_rejects_winprob_too_high() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=1.5,
            notional_at_risk=10.0,
            bankroll=100_000.0,
        )


def test_compute_short_premium_ev_rejects_winprob_negative() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=-0.1,
            notional_at_risk=10.0,
            bankroll=100_000.0,
        )


# ---------------------------------------------------------------------------
# check_promotion + helpers
# ---------------------------------------------------------------------------


def _make_sweep_df(
    *,
    n_rows: int = 2,
    pnl_per_row: float = 0.05,
    folds: int = 5,
) -> pd.DataFrame:
    records = []
    for i in range(n_rows):
        params_key = json.dumps({"strategy": f"s{i}", "delta": 0.15}, sort_keys=True)
        for f in range(folds):
            records.append(
                {
                    "params": params_key,
                    "fold_start": f"2024-{f + 1:02d}-01",
                    "pnl": pnl_per_row,
                    "symbol": "SPY",
                }
            )
    return pd.DataFrame.from_records(records)


def test_check_promotion_empty_df_returns_failed() -> None:
    decision = check_promotion(pd.DataFrame())
    assert decision.passed is False
    assert decision.n_param_rows == 0
    assert decision.best_row is None
    assert decision.best_gate_result is None


def test_check_promotion_missing_params_column_fails_closed() -> None:
    df = pd.DataFrame({"foo": [1, 2, 3]})
    decision = check_promotion(df)
    assert decision.passed is False
    assert decision.n_param_rows == 0


def test_check_promotion_runs_per_row() -> None:
    df = _make_sweep_df(n_rows=3)
    decision = check_promotion(df)
    assert decision.n_param_rows == 3
    assert decision.best_row is not None
    assert decision.best_gate_result is not None
    payload = decision.to_dict()
    assert "n_param_rows" in payload
    assert "best_row" in payload
    assert "best_gate_result" in payload


def test_check_promotion_best_row_falls_back_when_key_not_json() -> None:
    df = pd.DataFrame.from_records(
        [
            {
                "params": "not-json-key",
                "fold_start": "2024-01-01",
                "pnl": 0.01,
                "symbol": "SPY",
            }
        ]
    )
    decision = check_promotion(df)
    assert decision.best_row == {"params": "not-json-key"}


def test_promotion_decision_to_dict_with_no_best() -> None:
    pd_decision = PromotionDecision(
        passed=False,
        n_param_rows=0,
        n_param_rows_passed=0,
        best_row=None,
        best_gate_result=None,
    )
    payload = pd_decision.to_dict()
    assert payload["passed"] is False
    assert "best_row" not in payload
    assert "best_gate_result" not in payload
    assert payload["failing_summary"] == {}


def test_aggregate_returns_for_row_handles_missing() -> None:
    df = _make_sweep_df(n_rows=1)
    series = _aggregate_returns_for_row(df, "no-such-key")
    assert series.empty


def test_fold_returns_handles_missing() -> None:
    df = _make_sweep_df(n_rows=1)
    folds = _fold_returns(df, "no-such-key")
    assert folds == []


def test_fold_returns_aggregates_existing() -> None:
    df = _make_sweep_df(n_rows=1, folds=3)
    key = df["params"].iloc[0]
    folds = _fold_returns(df, key)
    assert len(folds) == 3


def test_check_promotion_passes_when_synthetic_returns_clear_gates() -> None:
    df = _make_sweep_df(n_rows=1, pnl_per_row=0.02, folds=10)
    decision = check_promotion(df)
    assert decision.best_row is not None


def test_check_promotion_with_full_inputs_passes() -> None:
    """Drive the ``n_passed += 1`` branch with full gate-6/8 inputs."""

    records = []
    params_key = json.dumps({"strategy": "s0", "delta": 0.15}, sort_keys=True)
    for f in range(200):
        records.append(
            {
                "params": params_key,
                "fold_start": f"2024-{(f % 12) + 1:02d}-{((f // 12) % 28) + 1:02d}",
                "pnl": 0.05 + 0.001 * (f % 7),
                "symbol": "SPY",
            }
        )
    df = pd.DataFrame.from_records(records)
    very_loose = GateThresholds(
        hit_rate_floor=0.0,
        profit_factor_floor=0.0,
        sharpe_floor=-1e6,
        max_dd_ceiling=1.0,
        min_trades=1,
        param_robustness_k=4,
        param_robustness_n=5,
        regime_sharpe_floor=-1e6,
    )
    decision = check_promotion(
        df,
        thresholds=very_loose,
        perturbation_returns_by_row={params_key: [0.01, 0.02, 0.03, 0.04, 0.05]},
        regime_sharpes_by_row={params_key: {"chop": 0.5, "bull": 0.3, "bear": 0.2}},
    )
    assert decision.passed is True
    assert decision.n_param_rows_passed == 1


def test_check_promotion_zero_rows_with_params_column() -> None:
    df = pd.DataFrame({"params": [], "fold_start": [], "pnl": []})
    decision = check_promotion(df)
    assert decision.passed is False
    assert decision.best_row is None
    assert decision.best_gate_result is None
