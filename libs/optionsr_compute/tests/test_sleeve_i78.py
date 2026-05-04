"""Unit tests for ``optionsr_compute.sleeves.sleeve_i78`` — 100% coverage target."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from optionsr_compute.eight_gate import GateThresholds
from optionsr_compute.sleeves.sleeve_i78 import (
    ASSIGNMENT_RISK_BPS,
    DEFAULT_UNIVERSE_SIZE,
    DTE_MAX,
    DTE_MIN,
    EARNINGS_EXCLUSION_DAYS,
    MIN_UNIVERSE_SIZE,
    NOTIONAL_RISK_CAP,
    SLEEVE_I78_MAX_DD_CEILING,
    WEEKEND_GAP_BPS,
    IVRankRow,
    PromotionDecision,
    WeeklyShortPremiumEV,
    _aggregate_returns_for_row,
    _fold_returns,
    _is_combo_viable,
    build_param_grid,
    build_universe,
    check_promotion,
    compute_short_premium_ev,
    sleeve_i78_thresholds,
)


def _base_combo(**overrides: object) -> dict[str, object]:
    """Helper returning a clean, viable combo so tests can perturb one axis."""

    combo: dict[str, object] = {
        "entry_day": "tuesday",
        "structure": "short_put_vertical_5w",
        "iv_rank_floor": 50,
        "short_delta": 0.15,
        "profit_target": 0.50,
        "weekend_gap": "hold_friday",
        "earnings_buffer_days": 2,
        "dte_min": DTE_MIN,
        "dte_max": DTE_MAX,
    }
    combo.update(overrides)
    return combo


# ---------------------------------------------------------------------------
# Locked constants
# ---------------------------------------------------------------------------


def test_locked_constants_match_prompt() -> None:
    assert SLEEVE_I78_MAX_DD_CEILING == 0.18
    assert NOTIONAL_RISK_CAP == 0.015
    assert ASSIGNMENT_RISK_BPS == 13.0
    assert WEEKEND_GAP_BPS == 4.0
    assert MIN_UNIVERSE_SIZE == 20
    assert EARNINGS_EXCLUSION_DAYS == 2
    assert (DTE_MIN, DTE_MAX) == (7, 8)
    assert DEFAULT_UNIVERSE_SIZE == 30


# ---------------------------------------------------------------------------
# build_param_grid + viability filter
# ---------------------------------------------------------------------------


def test_build_param_grid_size_in_target_band() -> None:
    rows = build_param_grid()
    # ~240-target post viability filter; allow [150, 320] for healthy band.
    assert 150 <= len(rows) <= 320


def test_build_param_grid_carries_all_keys() -> None:
    rows = build_param_grid()
    expected_keys = {
        "entry_day",
        "structure",
        "iv_rank_floor",
        "short_delta",
        "profit_target",
        "weekend_gap",
        "earnings_buffer_days",
        "dte_min",
        "dte_max",
    }
    assert all(set(r.keys()) == expected_keys for r in rows)


def test_build_param_grid_dte_band_locked() -> None:
    rows = build_param_grid()
    assert all(r["dte_min"] == DTE_MIN and r["dte_max"] == DTE_MAX for r in rows)


def test_viability_kills_iron_condor_d20_pt75() -> None:
    combo = _base_combo(
        structure="iron_condor_10w",
        iv_rank_floor=70,
        short_delta=0.20,
        profit_target=0.75,
    )
    assert not _is_combo_viable(combo)


def test_viability_kills_naked_put_high_delta_low_ivr() -> None:
    combo = _base_combo(structure="short_put_naked", short_delta=0.20, iv_rank_floor=50)
    assert not _is_combo_viable(combo)


def test_viability_kills_d20_low_ivr_global() -> None:
    combo = _base_combo(short_delta=0.20, iv_rank_floor=30)
    assert not _is_combo_viable(combo)


def test_viability_kills_iron_condor_low_ivr_low_delta() -> None:
    combo = _base_combo(structure="iron_condor_10w", short_delta=0.10, iv_rank_floor=30)
    assert not _is_combo_viable(combo)


def test_viability_kills_monday_short_buffer() -> None:
    combo = _base_combo(entry_day="monday", earnings_buffer_days=2)
    assert not _is_combo_viable(combo)


def test_viability_kills_close_thursday_low_delta_low_pt() -> None:
    combo = _base_combo(
        weekend_gap="close_thursday",
        short_delta=0.10,
        profit_target=0.50,
    )
    assert not _is_combo_viable(combo)


def test_viability_kills_defensive_roll_naked() -> None:
    combo = _base_combo(structure="short_put_naked", weekend_gap="defensive_roll")
    assert not _is_combo_viable(combo)


def test_viability_kills_naked_thin_high_pt() -> None:
    combo = _base_combo(structure="short_put_naked", short_delta=0.10, profit_target=0.75)
    assert not _is_combo_viable(combo)


def test_viability_kills_vertical_high_ivr_close_thu_low_pt() -> None:
    combo = _base_combo(
        structure="short_put_vertical_5w",
        iv_rank_floor=70,
        weekend_gap="close_thursday",
        profit_target=0.50,
    )
    assert not _is_combo_viable(combo)


def test_viability_kills_iron_condor_low_ivr_any_delta() -> None:
    combo = _base_combo(structure="iron_condor_10w", iv_rank_floor=30, short_delta=0.15)
    assert not _is_combo_viable(combo)


def test_viability_kills_tuesday_naked_d10_buffer5() -> None:
    combo = _base_combo(
        entry_day="tuesday",
        structure="short_put_naked",
        short_delta=0.10,
        earnings_buffer_days=5,
    )
    assert not _is_combo_viable(combo)


def test_viability_passes_clean_combo() -> None:
    combo = _base_combo()
    assert _is_combo_viable(combo)


def test_viability_passes_naked_high_ivr_high_delta() -> None:
    combo = _base_combo(
        structure="short_put_naked",
        iv_rank_floor=70,
        short_delta=0.20,
        weekend_gap="hold_friday",
    )
    assert _is_combo_viable(combo)


def test_viability_passes_iron_condor_high_ivr_low_delta() -> None:
    combo = _base_combo(
        structure="iron_condor_10w",
        iv_rank_floor=70,
        short_delta=0.10,
        profit_target=0.50,
        weekend_gap="defensive_roll",
    )
    assert _is_combo_viable(combo)


def test_viability_passes_monday_5d_buffer() -> None:
    combo = _base_combo(entry_day="monday", earnings_buffer_days=5)
    assert _is_combo_viable(combo)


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
        IVRankRow(symbol="F", iv_rank=85.0, has_earnings_in_window=True),
        IVRankRow(symbol="G", iv_rank=70.0, has_weekly_options=False),
    ]
    pad = [IVRankRow(symbol=f"P{i:02d}", iv_rank=float(20 + i)) for i in range(MIN_UNIVERSE_SIZE)]
    out = build_universe(size=3, iv_rank_lookup=rows + pad)
    assert out[0] == "B"
    for symbol in ("D", "E", "F", "G"):
        assert symbol not in out


def test_build_universe_raises_on_collapse() -> None:
    rows = [IVRankRow(symbol="A", iv_rank=99.0)]
    with pytest.raises(ValueError, match="universe collapsed"):
        build_universe(iv_rank_lookup=rows)


# ---------------------------------------------------------------------------
# Thresholds carve-out
# ---------------------------------------------------------------------------


def test_sleeve_i78_thresholds_carveout_and_8gate_overrides() -> None:
    th = sleeve_i78_thresholds()
    assert isinstance(th, GateThresholds)
    assert th.max_dd_ceiling == SLEEVE_I78_MAX_DD_CEILING == 0.18
    # Prompt overrides: hit ≥ 55%, PF ≥ 1.30, Sharpe ≥ 1.0, sample ≥ 150.
    assert th.hit_rate_floor == 0.55
    assert th.profit_factor_floor == 1.30
    assert th.sharpe_floor == 1.0
    assert th.min_trades == 150


# ---------------------------------------------------------------------------
# WeeklyShortPremiumEV / compute_short_premium_ev
# ---------------------------------------------------------------------------


def test_weekly_short_premium_ev_value_with_haircuts() -> None:
    ev = WeeklyShortPremiumEV(
        raw_credit=1.00,
        expected_max_loss=4.00,
        win_probability=0.80,
    )
    haircut_bps = ASSIGNMENT_RISK_BPS + WEEKEND_GAP_BPS
    expected_haircut = 1.00 * (haircut_bps / 10_000.0)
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
    assert isinstance(ev, WeeklyShortPremiumEV)
    assert ev.assignment_risk_bps == ASSIGNMENT_RISK_BPS
    assert ev.weekend_gap_bps == WEEKEND_GAP_BPS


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
            bankroll=-1.0,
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


def test_compute_short_premium_ev_rejects_bad_winprob_high() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=1.5,
            notional_at_risk=10.0,
            bankroll=100_000.0,
        )


def test_compute_short_premium_ev_rejects_bad_winprob_low() -> None:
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
        params_key = json.dumps({"structure": f"s{i}", "delta": 0.15}, sort_keys=True)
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
    decision = PromotionDecision(
        passed=False,
        n_param_rows=0,
        n_param_rows_passed=0,
        best_row=None,
        best_gate_result=None,
    )
    payload = decision.to_dict()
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


def test_check_promotion_uses_passed_thresholds() -> None:
    """Override thresholds path is exercised when caller passes its own."""

    df = _make_sweep_df(n_rows=1)
    th = GateThresholds(max_dd_ceiling=0.5)
    decision = check_promotion(df, thresholds=th)
    assert decision.best_gate_result is not None
    assert decision.best_gate_result.thresholds.max_dd_ceiling == 0.5


def test_check_promotion_with_full_inputs_passes() -> None:
    """Drive the ``n_passed += 1`` branch with full gate-6/8 inputs."""

    records = []
    params_key = json.dumps({"structure": "s0", "delta": 0.15}, sort_keys=True)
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
