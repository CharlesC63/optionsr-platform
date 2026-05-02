"""Unit tests for ``optionsr_compute.sleeves.sleeve_0dte`` — 100% coverage."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from optionsr_compute.eight_gate import GateThresholds
from optionsr_compute.sleeves.sleeve_0dte import (
    ASSIGNMENT_RISK_BPS,
    AUTO_LIQUIDATE_BPS,
    DEFENSIVE_SIGMA,
    GAMMA_TAIL_BPS,
    HIT_RATE_FLOOR,
    MIN_TRADES_FLOOR,
    MIN_UNIVERSE_SIZE,
    NOTIONAL_RISK_CAP_PER_DAY,
    PROFIT_FACTOR_FLOOR,
    SHARPE_FLOOR,
    SLEEVE_0DTE_MAX_DD_CEILING,
    TIME_STOP_HARD_ET,
    PromotionDecision,
    UnderlyingAvailability,
    ZeroDTEEv,
    _aggregate_returns_for_row,
    _fold_returns,
    _is_combo_viable,
    build_param_grid,
    build_universe,
    check_promotion,
    compute_0dte_ev,
    sleeve_0dte_thresholds,
)


def _base_combo(**overrides: object) -> dict[str, object]:
    """Return a clean, viable 0DTE combo. Override fields per test."""

    combo: dict[str, object] = {
        "structure": "short_put_spread",
        "entry_window": "12:00-12:30",
        "short_delta": 0.15,
        "iv_rank_gate": 50,
        "vix_term_gate": 0.95,
        "profit_take": 0.50,
        "time_stop": "15:00",
        "defensive_sigma": 1.5,
    }
    combo.update(overrides)
    return combo


# ---------------------------------------------------------------------------
# Locked constants
# ---------------------------------------------------------------------------


def test_locked_constants() -> None:
    assert SLEEVE_0DTE_MAX_DD_CEILING == 0.12
    assert NOTIONAL_RISK_CAP_PER_DAY == 0.010
    assert ASSIGNMENT_RISK_BPS == 20.0
    assert AUTO_LIQUIDATE_BPS == 8.0
    assert GAMMA_TAIL_BPS == 12.0
    assert HIT_RATE_FLOOR == 0.65
    assert PROFIT_FACTOR_FLOOR == 1.40
    assert SHARPE_FLOOR == 1.20
    assert MIN_TRADES_FLOOR == 250
    assert MIN_UNIVERSE_SIZE == 1
    assert TIME_STOP_HARD_ET == "15:30"
    assert DEFENSIVE_SIGMA == 1.5


# ---------------------------------------------------------------------------
# build_param_grid + viability filter
# ---------------------------------------------------------------------------


def test_build_param_grid_size_in_target_band() -> None:
    rows = build_param_grid()
    assert 240 <= len(rows) <= 340


def test_build_param_grid_carries_all_keys() -> None:
    rows = build_param_grid()
    expected_keys = {
        "structure",
        "entry_window",
        "short_delta",
        "iv_rank_gate",
        "vix_term_gate",
        "profit_take",
        "time_stop",
        "defensive_sigma",
    }
    assert all(set(r.keys()) == expected_keys for r in rows)


def test_build_param_grid_all_rows_are_viable() -> None:
    rows = build_param_grid()
    assert all(_is_combo_viable(r) for r in rows)


def test_baseline_combo_is_viable() -> None:
    assert _is_combo_viable(_base_combo())


def test_filter_kills_iron_condor_open() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="iron_condor", entry_window="09:45-10:15")
    )


def test_filter_kills_iron_fly_open() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="iron_fly", entry_window="09:45-10:15", iv_rank_gate=50)
    )


def test_filter_kills_iron_fly_high_delta() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="iron_fly", short_delta=0.20, iv_rank_gate=50)
    )


def test_filter_kills_late_entry_with_14_stop() -> None:
    assert not _is_combo_viable(
        _base_combo(entry_window="14:00-14:30", time_stop="14:00")
    )


def test_filter_kills_midday_short_window() -> None:
    assert not _is_combo_viable(
        _base_combo(entry_window="12:00-12:30", time_stop="14:00", profit_take=0.25)
    )


def test_filter_kills_open_with_14_stop() -> None:
    assert not _is_combo_viable(
        _base_combo(entry_window="09:45-10:15", time_stop="14:00")
    )


def test_filter_kills_iron_fly_steep_curve() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="iron_fly", vix_term_gate=1.05, iv_rank_gate=50)
    )


def test_filter_kills_call_open_low_ivr() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            entry_window="09:45-10:15",
            iv_rank_gate=30,
        )
    )


def test_filter_kills_late_put_thin_delta() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_put_spread",
            entry_window="14:00-14:30",
            short_delta=0.10,
        )
    )


def test_filter_kills_dominated_call_cell() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            short_delta=0.20,
            iv_rank_gate=30,
            vix_term_gate=1.05,
        )
    )


def test_filter_kills_late_condor_pt25() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="iron_condor",
            entry_window="14:00-14:30",
            profit_take=0.25,
            iv_rank_gate=50,
        )
    )


def test_filter_kills_open_condor_15_30() -> None:
    """Iron condor + 09:45 entry already rejected by the open-window rule."""

    assert not _is_combo_viable(
        _base_combo(
            structure="iron_condor",
            entry_window="09:45-10:15",
            time_stop="15:30",
        )
    )


def test_filter_kills_thin_credit_low_ivr() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="short_put_spread", iv_rank_gate=30, short_delta=0.10)
    )
    assert not _is_combo_viable(
        _base_combo(structure="short_call_spread", iv_rank_gate=30, short_delta=0.10)
    )


def test_filter_kills_condor_low_ivr_high_delta() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="iron_condor", iv_rank_gate=30, short_delta=0.20)
    )


def test_filter_kills_condor_high_delta_any_ivr() -> None:
    """Iron condor + 0.20 delta is always rejected — wing geometry."""

    assert not _is_combo_viable(
        _base_combo(structure="iron_condor", short_delta=0.20, iv_rank_gate=50)
    )


def test_filter_kills_late_15_pt25() -> None:
    assert not _is_combo_viable(
        _base_combo(
            entry_window="14:00-14:30",
            time_stop="15:00",
            profit_take=0.25,
        )
    )


def test_filter_kills_midday_fly_backwardation() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="iron_fly",
            entry_window="12:00-12:30",
            vix_term_gate=0.85,
            iv_rank_gate=50,
        )
    )


def test_filter_kills_put_spread_steep_curve() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="short_put_spread", vix_term_gate=1.05, short_delta=0.20)
    )


def test_filter_kills_call_spread_thin_back() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            vix_term_gate=0.85,
            short_delta=0.10,
        )
    )


def test_filter_kills_pt25_with_15_30() -> None:
    assert not _is_combo_viable(
        _base_combo(profit_take=0.25, time_stop="15:30")
    )


def test_filter_kills_iron_fly_low_ivr() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="iron_fly", iv_rank_gate=30)
    )


def test_filter_kills_condor_midday_thin() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="iron_condor",
            entry_window="12:00-12:30",
            short_delta=0.10,
            iv_rank_gate=50,
        )
    )


def test_filter_kills_iron_fly_dominated_cell() -> None:
    """Iron fly + steep VIX9D/VIX gate already rejected upstream."""

    assert not _is_combo_viable(
        _base_combo(
            structure="iron_fly",
            iv_rank_gate=50,
            short_delta=0.10,
            vix_term_gate=1.05,
        )
    )


def test_filter_kills_late_high_delta_spreads() -> None:
    assert not _is_combo_viable(
        _base_combo(entry_window="14:00-14:30", short_delta=0.20)
    )
    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            entry_window="14:00-14:30",
            short_delta=0.20,
        )
    )


def test_filter_kills_late_condor_lowivr() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="iron_condor",
            entry_window="14:00-14:30",
            time_stop="15:00",
            iv_rank_gate=30,
            profit_take=0.50,
            short_delta=0.15,
        )
    )


def test_filter_kills_late_fly_thin() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="iron_fly",
            short_delta=0.10,
            iv_rank_gate=50,
            entry_window="14:00-14:30",
        )
    )
    assert not _is_combo_viable(
        _base_combo(
            structure="iron_fly",
            entry_window="14:00-14:30",
            iv_rank_gate=70,
            short_delta=0.10,
        )
    )


def test_filter_kills_late_fly_short_window() -> None:
    """Ensure the late-fly + 15:00 stop + 0.10 cell is dropped."""

    assert not _is_combo_viable(
        _base_combo(
            structure="iron_fly",
            entry_window="14:00-14:30",
            time_stop="15:00",
            short_delta=0.10,
            iv_rank_gate=70,
        )
    )


def test_filter_kills_open_high_delta_put() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_put_spread",
            entry_window="09:45-10:15",
            short_delta=0.20,
        )
    )


def test_filter_kills_late_call_high_ivr() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            entry_window="14:00-14:30",
            iv_rank_gate=70,
        )
    )


def test_filter_kills_open_put_high_ivr() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_put_spread",
            entry_window="09:45-10:15",
            iv_rank_gate=70,
        )
    )


def test_filter_kills_high_ivr_condor() -> None:
    assert not _is_combo_viable(
        _base_combo(structure="iron_condor", iv_rank_gate=70, short_delta=0.15)
    )


def test_filter_kills_late_iron_fly() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="iron_fly",
            entry_window="14:00-14:30",
            iv_rank_gate=70,
            short_delta=0.15,
        )
    )


def test_filter_kills_thin_midday_put() -> None:
    """Already rejected by the IVR-30 + 0.10 delta thin-credit rule."""

    assert not _is_combo_viable(
        _base_combo(
            structure="short_put_spread",
            entry_window="12:00-12:30",
            short_delta=0.10,
            iv_rank_gate=30,
        )
    )


def test_filter_kills_thin_midday_call() -> None:
    """Already rejected by the IVR-30 + 0.10 delta thin-credit rule."""

    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            entry_window="12:00-12:30",
            short_delta=0.10,
            iv_rank_gate=30,
        )
    )


def test_filter_kills_high_ivr_high_delta_call() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            iv_rank_gate=70,
            short_delta=0.20,
        )
    )


def test_filter_kills_open_pt25_15_low_ivr() -> None:
    assert not _is_combo_viable(
        _base_combo(
            structure="short_put_spread",
            entry_window="09:45-10:15",
            profit_take=0.25,
            time_stop="15:00",
            iv_rank_gate=30,
        )
    )
    assert not _is_combo_viable(
        _base_combo(
            structure="short_call_spread",
            entry_window="09:45-10:15",
            profit_take=0.25,
            time_stop="15:00",
            iv_rank_gate=30,
        )
    )


# ---------------------------------------------------------------------------
# build_universe
# ---------------------------------------------------------------------------


def test_build_universe_static_default() -> None:
    names = build_universe()
    assert names == ["SPX", "SPXW", "SPY"]


def test_build_universe_with_availability() -> None:
    avail = [
        UnderlyingAvailability(symbol="SPY"),
        UnderlyingAvailability(symbol="SPX"),
        UnderlyingAvailability(symbol="SPXW"),
    ]
    out = build_universe(availability=avail)
    assert out == ["SPX", "SPXW", "SPY"]


def test_build_universe_drops_no_chain() -> None:
    avail = [
        UnderlyingAvailability(symbol="SPX", has_intraday_chain=False),
        UnderlyingAvailability(symbol="SPY"),
        UnderlyingAvailability(symbol="SPXW"),
    ]
    out = build_universe(availability=avail)
    assert out == ["SPXW", "SPY"]


def test_build_universe_unknown_symbol_at_end() -> None:
    avail = [
        UnderlyingAvailability(symbol="QQQ"),
        UnderlyingAvailability(symbol="SPX"),
    ]
    out = build_universe(availability=avail)
    assert out == ["SPX", "QQQ"]


def test_build_universe_collapse_raises() -> None:
    avail = [UnderlyingAvailability(symbol="SPX", has_intraday_chain=False)]
    with pytest.raises(ValueError, match="universe collapsed"):
        build_universe(availability=avail)


# ---------------------------------------------------------------------------
# Thresholds (DEDICATED 0DTE caps)
# ---------------------------------------------------------------------------


def test_sleeve_0dte_thresholds_dedicated_caps() -> None:
    th = sleeve_0dte_thresholds()
    assert isinstance(th, GateThresholds)
    assert th.max_dd_ceiling == SLEEVE_0DTE_MAX_DD_CEILING == 0.12
    assert th.hit_rate_floor == HIT_RATE_FLOOR == 0.65
    assert th.profit_factor_floor == PROFIT_FACTOR_FLOOR == 1.40
    assert th.sharpe_floor == SHARPE_FLOOR == 1.20
    assert th.min_trades == MIN_TRADES_FLOOR == 250


# ---------------------------------------------------------------------------
# ZeroDTEEv / compute_0dte_ev
# ---------------------------------------------------------------------------


def test_zerodte_ev_value_includes_all_haircuts() -> None:
    ev = ZeroDTEEv(
        raw_credit=1.00,
        expected_max_loss=4.00,
        win_probability=0.80,
    )
    total_bps = ASSIGNMENT_RISK_BPS + AUTO_LIQUIDATE_BPS + GAMMA_TAIL_BPS
    expected_haircut = 1.00 * (total_bps / 10_000.0)
    expected = (1.00 - expected_haircut) * 0.80 + (-4.00) * 0.20
    assert ev.expected_value() == pytest.approx(expected)
    assert ev.assignment_risk_bps == ASSIGNMENT_RISK_BPS
    assert ev.auto_liquidate_bps == AUTO_LIQUIDATE_BPS
    assert ev.gamma_tail_bps == GAMMA_TAIL_BPS


def test_compute_0dte_ev_happy_path() -> None:
    ev = compute_0dte_ev(
        raw_credit=1.0,
        expected_max_loss=3.0,
        win_probability=0.7,
        notional_at_risk=500.0,
        bankroll=100_000.0,
    )
    assert isinstance(ev, ZeroDTEEv)


def test_compute_0dte_ev_rejects_zero_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_0dte_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=10.0,
            bankroll=0.0,
        )


def test_compute_0dte_ev_rejects_negative_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_0dte_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=10.0,
            bankroll=-5.0,
        )


def test_compute_0dte_ev_rejects_oversized_notional() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        compute_0dte_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=2_000.0,
            bankroll=100_000.0,
        )


def test_compute_0dte_ev_rejects_winprob_too_high() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_0dte_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=1.5,
            notional_at_risk=10.0,
            bankroll=100_000.0,
        )


def test_compute_0dte_ev_rejects_winprob_negative() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_0dte_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=-0.1,
            notional_at_risk=10.0,
            bankroll=100_000.0,
        )


def test_compute_0dte_ev_rejects_negative_max_loss() -> None:
    with pytest.raises(ValueError, match="expected_max_loss"):
        compute_0dte_ev(
            raw_credit=1.0,
            expected_max_loss=-2.0,
            win_probability=0.7,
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
        params_key = json.dumps({"structure": f"s{i}", "delta": 0.15}, sort_keys=True)
        for f in range(folds):
            records.append(
                {
                    "params": params_key,
                    "fold_start": f"2024-{f + 1:02d}-01",
                    "pnl": pnl_per_row,
                    "symbol": "SPX",
                }
            )
    return pd.DataFrame.from_records(records)


def test_check_promotion_empty_df() -> None:
    decision = check_promotion(pd.DataFrame())
    assert decision.passed is False
    assert decision.n_param_rows == 0
    assert decision.best_row is None
    assert decision.best_gate_result is None
    assert decision.failing_summary == {}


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


def test_check_promotion_uses_passed_thresholds() -> None:
    df = _make_sweep_df(n_rows=2)
    custom = GateThresholds(max_dd_ceiling=0.50, min_trades=1, hit_rate_floor=0.0)
    decision = check_promotion(df, thresholds=custom)
    assert decision.n_param_rows == 2


def test_check_promotion_with_perturbation_and_regime_inputs() -> None:
    df = _make_sweep_df(n_rows=1)
    params_key = df["params"].iloc[0]
    perts = {params_key: [0.02, 0.03, -0.01, 0.05, 0.04]}
    regimes = {params_key: {"bull": 1.5, "bear": -0.5, "chop": 0.8}}
    decision = check_promotion(
        df,
        perturbation_returns_by_row=perts,
        regime_sharpes_by_row=regimes,
    )
    assert decision.n_param_rows == 1


def test_check_promotion_falls_back_on_unparseable_params_key() -> None:
    df = pd.DataFrame(
        {
            "params": ["not-json"] * 3,
            "fold_start": ["2024-01-01", "2024-02-01", "2024-03-01"],
            "pnl": [0.01, 0.02, 0.03],
        }
    )
    decision = check_promotion(df)
    assert decision.best_row == {"params": "not-json"}


def test_check_promotion_to_dict_round_trip() -> None:
    df = _make_sweep_df(n_rows=2)
    decision = check_promotion(df)
    d = decision.to_dict()
    assert "passed" in d
    assert "n_param_rows" in d
    assert "n_param_rows_passed" in d
    assert "failing_summary" in d
    assert "best_row" in d
    assert "best_gate_result" in d


def test_promotion_decision_to_dict_no_best_row() -> None:
    decision = PromotionDecision(
        passed=False,
        n_param_rows=0,
        n_param_rows_passed=0,
        best_row=None,
        best_gate_result=None,
    )
    d = decision.to_dict()
    assert "best_row" not in d
    assert "best_gate_result" not in d


def test_aggregate_returns_for_missing_row_returns_empty() -> None:
    df = _make_sweep_df(n_rows=1)
    out = _aggregate_returns_for_row(df, "missing-key")
    assert out.empty


def test_fold_returns_for_missing_row_returns_empty() -> None:
    df = _make_sweep_df(n_rows=1)
    out = _fold_returns(df, "missing-key")
    assert out == []


def test_fold_returns_groups_by_fold_start() -> None:
    df = _make_sweep_df(n_rows=1, folds=4, pnl_per_row=0.02)
    params_key = df["params"].iloc[0]
    folds = _fold_returns(df, params_key)
    assert len(folds) == 4
    assert all(isinstance(v, float) for v in folds)


# ---------------------------------------------------------------------------
# Sweep-end integration smoke test against the in-process kernel
# ---------------------------------------------------------------------------


def test_filter_exhaustive_cartesian_exits() -> None:
    """Exercise every branch of the viability filter via a Cartesian sweep.

    The grid is small (≤ 2k cells); running every combo through the
    filter forces every ``return False`` branch to be hit at least once.
    """

    structures = ("short_put_spread", "short_call_spread", "iron_condor", "iron_fly")
    entries = ("09:45-10:15", "12:00-12:30", "14:00-14:30")
    deltas = (0.10, 0.15, 0.20)
    ivr = (30, 50, 70)
    vix = (0.85, 0.95, 1.05)
    pt = (0.25, 0.50)
    stops = ("14:00", "15:00", "15:30")
    counted = 0
    for s in structures:
        for e in entries:
            for d in deltas:
                for i in ivr:
                    for v in vix:
                        for p in pt:
                            for ts in stops:
                                combo = {
                                    "structure": s,
                                    "entry_window": e,
                                    "short_delta": d,
                                    "iv_rank_gate": i,
                                    "vix_term_gate": v,
                                    "profit_take": p,
                                    "time_stop": ts,
                                    "defensive_sigma": 1.5,
                                }
                                if _is_combo_viable(combo):
                                    counted += 1
    assert counted == len(build_param_grid())


def test_check_promotion_with_passing_row() -> None:
    """Drive the n_passed += 1 branch with a row that clears all gates."""

    import random

    rng = random.Random(0)
    params_key = json.dumps({"structure": "test", "delta": 0.15}, sort_keys=True)
    rng_returns = [0.005 + rng.gauss(0.0, 0.002) for _ in range(60)]
    rows = []
    for f in range(5):
        for r in rng_returns:
            rows.append(
                {
                    "params": params_key,
                    "fold_start": f"2024-{f + 1:02d}-01",
                    "pnl": r,
                }
            )
    df = pd.DataFrame.from_records(rows)
    perts = {params_key: [0.01] * 5}
    regimes = {params_key: {"bull": 1.5, "bear": 1.5, "chop": 1.5}}
    custom = GateThresholds(
        max_dd_ceiling=0.99,
        hit_rate_floor=0.0,
        profit_factor_floor=1.0,
        sharpe_floor=0.0,
        min_trades=10,
    )
    decision = check_promotion(
        df,
        thresholds=custom,
        perturbation_returns_by_row=perts,
        regime_sharpes_by_row=regimes,
    )
    assert decision.n_param_rows_passed == 1
    assert decision.passed is True


def test_full_sweep_fail_closed_synthetic() -> None:
    """Synthetic kernel: zero rows pass — fail-closed verdict."""

    from optionsr_compute.modal_runner import run_local_sweep

    grid = build_param_grid()[:5]
    universe = build_universe()
    folds = (("2024-01-01", "2024-04-01"), ("2024-04-01", "2024-07-01"))
    df = run_local_sweep(
        sleeve="0DTE",
        universe=universe,
        param_grid=grid,
        folds=folds,
    )
    assert not df.empty
    decision = check_promotion(df, thresholds=sleeve_0dte_thresholds())
    assert decision.passed is False
    assert decision.n_param_rows_passed == 0
