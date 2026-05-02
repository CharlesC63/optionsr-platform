"""Unit tests for ``optionsr_compute.sleeves.sleeve_a2`` -- 100% coverage target."""

from __future__ import annotations

import json
import math

import pandas as pd
import pytest
from optionsr_compute.sleeves.sleeve_a2 import (
    DEFAULT_BUDGET_USD,
    DEFAULT_COST_PER_JOB_USD,
    DEFAULT_UNIVERSE_SIZE,
    EV_FLOOR,
    HIT_RATE_FLOOR,
    KELLY_CEILING,
    KELLY_FLOOR,
    MAX_DD_CEILING,
    MAX_UNIVERSE_SIZE,
    MIN_SAMPLE,
    MIN_UNIVERSE_SIZE,
    NOTIONAL_RISK_CAP,
    OOS_IS_RATIO_FLOOR,
    PROFIT_FACTOR_FLOOR,
    SHARPE_FLOOR,
    SPREAD_HAIRCUT_BPS,
    T_STAT_FLOOR,
    THETA_BLEED_PER_DAY_BPS,
    GateOutcome,
    GateResult,
    LongCallEV,
    PromotionDecision,
    SleeveA2Thresholds,
    TrendRow,
    _aggregate_returns_for_row,
    _ev,
    _hit_rate,
    _is_combo_viable,
    _max_drawdown,
    _profit_factor,
    _safe_float,
    _sharpe,
    _split_is_oos,
    _t_stat,
    assert_within_budget,
    build_param_grid,
    build_universe,
    check_promotion,
    compute_long_call_ev,
    estimate_job_count,
    estimate_sweep_cost_usd,
    evaluate_a2_gates,
    quarter_kelly_fraction,
    sleeve_a2_thresholds,
)

# ---------------------------------------------------------------------------
# Constants -- locked thresholds (regression-on-edit).
# ---------------------------------------------------------------------------


def test_locked_thresholds_match_c1_5() -> None:
    """The C1.5 brief locks these eight gates verbatim."""

    assert SHARPE_FLOOR == 1.0
    assert MAX_DD_CEILING == 0.15
    assert MIN_SAMPLE == 150
    assert HIT_RATE_FLOOR == 0.45
    assert PROFIT_FACTOR_FLOOR == 1.4
    assert T_STAT_FLOOR == 2.0
    assert OOS_IS_RATIO_FLOOR == 0.7
    assert EV_FLOOR == 0.0


def test_locked_friction_constants() -> None:
    assert NOTIONAL_RISK_CAP == 0.015
    assert SPREAD_HAIRCUT_BPS == 25.0
    assert THETA_BLEED_PER_DAY_BPS == 8.0


def test_locked_budget_and_universe_size() -> None:
    assert DEFAULT_BUDGET_USD == 40.0
    assert DEFAULT_COST_PER_JOB_USD == 0.001
    assert MIN_UNIVERSE_SIZE == 30
    assert MAX_UNIVERSE_SIZE == 40
    assert DEFAULT_UNIVERSE_SIZE == 35


def test_locked_kelly_bounds() -> None:
    assert KELLY_FLOOR == 0.0
    assert KELLY_CEILING == 0.25


# ---------------------------------------------------------------------------
# build_param_grid + viability filter -- exercise every prune branch.
# ---------------------------------------------------------------------------


def _baseline_combo() -> dict[str, object]:
    """A combo that passes the viability filter -- the canonical row."""

    return {
        "ema_pair": (20, 50),
        "trend_filter": "slope_200d_pos",
        "adx_threshold": 20,
        "entry_trigger": "ema_touch_and_close_above",
        "exit_logic": "swing_high_target",
        "dte_band": "30_45",
        "delta_band": "0_55_65",
    }


def test_build_param_grid_in_target_band() -> None:
    rows = build_param_grid()
    # §C1.2 target ~220 rows; allow [150, 350] band so a single
    # legitimate prune-rule edit doesn't break the regression test.
    assert 150 <= len(rows) <= 350


def test_build_param_grid_carries_all_keys() -> None:
    rows = build_param_grid()
    expected = {
        "ema_pair",
        "trend_filter",
        "adx_threshold",
        "entry_trigger",
        "exit_logic",
        "dte_band",
        "delta_band",
    }
    assert all(set(r.keys()) == expected for r in rows)


def test_baseline_combo_passes() -> None:
    assert _is_combo_viable(_baseline_combo())


def test_viability_kills_8_20_with_loose_trend() -> None:
    combo = _baseline_combo()
    combo["ema_pair"] = (8, 20)
    combo["trend_filter"] = "slope_200d_pos"
    assert not _is_combo_viable(combo)


def test_viability_kills_50_100_with_short_dte() -> None:
    combo = _baseline_combo()
    combo["ema_pair"] = (50, 100)
    combo["dte_band"] = "30_45"
    combo["exit_logic"] = "trailing_stop_chandelier"
    assert not _is_combo_viable(combo)


def test_viability_kills_stoch_cross_up_with_off_pair() -> None:
    combo = _baseline_combo()
    combo["entry_trigger"] = "stoch_cross_up"
    combo["ema_pair"] = (10, 30)
    assert not _is_combo_viable(combo)


def test_viability_kills_rsi2_under_adx20() -> None:
    combo = _baseline_combo()
    combo["entry_trigger"] = "momentum_reset_rsi2"
    combo["adx_threshold"] = 15
    combo["trend_filter"] = "slope_200d_pos"
    assert not _is_combo_viable(combo)


def test_viability_kills_chandelier_at_30_45() -> None:
    combo = _baseline_combo()
    combo["exit_logic"] = "trailing_stop_chandelier"
    combo["dte_band"] = "30_45"
    assert not _is_combo_viable(combo)


def test_viability_kills_rmultiple_with_slow_pair() -> None:
    combo = _baseline_combo()
    combo["ema_pair"] = (20, 100)
    combo["exit_logic"] = "fixed_r_multiple_1_5"
    combo["dte_band"] = "60_90"
    combo["delta_band"] = "0_65_75"
    assert not _is_combo_viable(combo)


def test_viability_kills_touch_close_with_off_pair() -> None:
    combo = _baseline_combo()
    combo["ema_pair"] = (10, 30)
    combo["entry_trigger"] = "ema_touch_and_close_above"
    assert not _is_combo_viable(combo)


def test_viability_kills_deep_itm_short_dte() -> None:
    combo = _baseline_combo()
    combo["delta_band"] = "0_65_75"
    combo["dte_band"] = "30_45"
    assert not _is_combo_viable(combo)


def test_viability_kills_atm_long_dte() -> None:
    combo = _baseline_combo()
    combo["delta_band"] = "0_45_55"
    combo["dte_band"] = "60_90"
    combo["entry_trigger"] = "stoch_cross_up"
    combo["exit_logic"] = "trailing_stop_chandelier"
    assert not _is_combo_viable(combo)


def test_viability_kills_slope50_above_200_with_adx15() -> None:
    combo = _baseline_combo()
    combo["trend_filter"] = "slope_50d_above_200d"
    combo["adx_threshold"] = 15
    assert not _is_combo_viable(combo)


def test_viability_kills_above_200_sma_under_adx25() -> None:
    combo = _baseline_combo()
    combo["trend_filter"] = "above_200d_sma"
    combo["adx_threshold"] = 20
    assert not _is_combo_viable(combo)


def test_viability_kills_swing_high_off_pair() -> None:
    combo = _baseline_combo()
    combo["ema_pair"] = (10, 30)
    combo["exit_logic"] = "swing_high_target"
    combo["entry_trigger"] = "reversal_candle"
    assert not _is_combo_viable(combo)


def test_viability_kills_adx15_with_strict_trend() -> None:
    combo = _baseline_combo()
    combo["adx_threshold"] = 15
    combo["trend_filter"] = "slope_200d_pos_strong"
    assert not _is_combo_viable(combo)


def test_viability_kills_reversal_with_off_pair() -> None:
    combo = _baseline_combo()
    combo["entry_trigger"] = "reversal_candle"
    combo["ema_pair"] = (10, 30)
    combo["exit_logic"] = "fixed_r_multiple_1_5"
    assert not _is_combo_viable(combo)


def test_viability_kills_reversal_at_long_dte() -> None:
    combo = _baseline_combo()
    combo["entry_trigger"] = "reversal_candle"
    combo["dte_band"] = "60_90"
    combo["delta_band"] = "0_65_75"
    combo["exit_logic"] = "trailing_stop_chandelier"
    assert not _is_combo_viable(combo)


def test_viability_kills_strict_trend_off_pair() -> None:
    combo = _baseline_combo()
    combo["trend_filter"] = "slope_200d_pos_strong"
    combo["ema_pair"] = (10, 30)
    combo["entry_trigger"] = "reversal_candle"
    assert not _is_combo_viable(combo)


def test_viability_kills_strict_trend_long_dte() -> None:
    combo = _baseline_combo()
    combo["trend_filter"] = "slope_200d_pos_strong"
    combo["dte_band"] = "60_90"
    combo["delta_band"] = "0_65_75"
    combo["exit_logic"] = "trailing_stop_chandelier"
    assert not _is_combo_viable(combo)


def test_viability_kills_deep_itm_mid_dte() -> None:
    combo = _baseline_combo()
    combo["delta_band"] = "0_65_75"
    combo["dte_band"] = "45_60"
    combo["exit_logic"] = "trailing_stop_chandelier"
    assert not _is_combo_viable(combo)


def test_viability_kills_chandelier_off_pair() -> None:
    combo = _baseline_combo()
    combo["exit_logic"] = "trailing_stop_chandelier"
    combo["ema_pair"] = (10, 30)
    combo["dte_band"] = "45_60"
    combo["entry_trigger"] = "reversal_candle"
    assert not _is_combo_viable(combo)


def test_viability_kills_touch_close_low_adx() -> None:
    combo = _baseline_combo()
    combo["entry_trigger"] = "ema_touch_and_close_above"
    combo["adx_threshold"] = 15
    combo["trend_filter"] = "slope_200d_pos"
    assert not _is_combo_viable(combo)


def test_viability_kills_20_100_with_adx15() -> None:
    combo = _baseline_combo()
    combo["ema_pair"] = (20, 100)
    combo["adx_threshold"] = 15
    combo["trend_filter"] = "slope_200d_pos"
    combo["exit_logic"] = "trailing_stop_chandelier"
    combo["entry_trigger"] = "reversal_candle"
    assert not _is_combo_viable(combo)


def test_viability_kills_atm_at_mid_dte() -> None:
    combo = _baseline_combo()
    combo["delta_band"] = "0_45_55"
    combo["dte_band"] = "45_60"
    combo["exit_logic"] = "trailing_stop_chandelier"
    assert not _is_combo_viable(combo)


def test_viability_kills_slope50_under_adx25() -> None:
    combo = _baseline_combo()
    combo["trend_filter"] = "slope_50d_above_200d"
    combo["adx_threshold"] = 15
    assert not _is_combo_viable(combo)


def test_viability_kills_above200_off_pair() -> None:
    combo = _baseline_combo()
    combo["trend_filter"] = "above_200d_sma"
    combo["adx_threshold"] = 25
    combo["ema_pair"] = (10, 30)
    combo["exit_logic"] = "fixed_r_multiple_1_5"
    assert not _is_combo_viable(combo)


def test_viability_kills_rsi2_off_pair() -> None:
    combo = _baseline_combo()
    combo["entry_trigger"] = "momentum_reset_rsi2"
    combo["ema_pair"] = (10, 30)
    combo["adx_threshold"] = 20
    combo["trend_filter"] = "slope_200d_pos"
    combo["exit_logic"] = "fixed_r_multiple_1_5"
    assert not _is_combo_viable(combo)


# ---------------------------------------------------------------------------
# build_universe
# ---------------------------------------------------------------------------


def test_build_universe_static_default() -> None:
    names = build_universe()
    assert len(names) == DEFAULT_UNIVERSE_SIZE
    assert names[0] == "AAPL"


def test_build_universe_static_custom_size() -> None:
    names = build_universe(size=30)
    assert len(names) == 30


def test_build_universe_size_too_small_raises() -> None:
    with pytest.raises(ValueError, match="outside permitted range"):
        build_universe(size=10)


def test_build_universe_size_too_big_raises() -> None:
    with pytest.raises(ValueError, match="outside permitted range"):
        build_universe(size=100)


def test_build_universe_lookup_filters_and_sorts() -> None:
    """Lookup path: sort desc by slope then ADX, drop ineligible."""

    rows = [
        TrendRow(symbol="A", slope_200d=0.10, adx_14d=25.0),
        TrendRow(symbol="B", slope_200d=0.20, adx_14d=30.0),
        TrendRow(symbol="C", slope_200d=0.05, adx_14d=21.0),
        TrendRow(
            symbol="D",
            slope_200d=0.30,
            adx_14d=40.0,
            optionable=False,
        ),
        TrendRow(
            symbol="E",
            slope_200d=0.40,
            adx_14d=50.0,
            has_corp_action_in_window=True,
        ),
        TrendRow(
            symbol="F",
            slope_200d=-0.05,
            adx_14d=22.0,
        ),
        TrendRow(symbol="G", slope_200d=0.10, adx_14d=10.0),
    ]
    pad = [
        TrendRow(symbol=f"P{i:02d}", slope_200d=0.05, adx_14d=22.0)
        for i in range(MIN_UNIVERSE_SIZE)
    ]
    out = build_universe(size=30, trend_lookup=rows + pad)
    assert "D" not in out  # not optionable
    assert "E" not in out  # corp action
    assert "F" not in out  # slope too low
    assert "G" not in out  # adx too low
    # B is highest slope -> first
    assert out[0] == "B"


def test_build_universe_lookup_collapse_raises() -> None:
    rows = [TrendRow(symbol="A", slope_200d=0.10, adx_14d=22.0)]
    with pytest.raises(ValueError, match="universe collapsed"):
        build_universe(size=30, trend_lookup=rows)


# ---------------------------------------------------------------------------
# Thresholds dataclass
# ---------------------------------------------------------------------------


def test_thresholds_factory_defaults() -> None:
    th = sleeve_a2_thresholds()
    assert isinstance(th, SleeveA2Thresholds)
    assert th.sharpe_floor == SHARPE_FLOOR
    assert th.max_dd_ceiling == MAX_DD_CEILING
    assert th.min_sample == MIN_SAMPLE
    assert th.hit_rate_floor == HIT_RATE_FLOOR
    assert th.profit_factor_floor == PROFIT_FACTOR_FLOOR
    assert th.t_stat_floor == T_STAT_FLOOR
    assert th.oos_is_ratio_floor == OOS_IS_RATIO_FLOOR
    assert th.ev_floor == EV_FLOOR


# ---------------------------------------------------------------------------
# LongCallEV / compute_long_call_ev
# ---------------------------------------------------------------------------


def test_long_call_ev_value_with_haircut() -> None:
    ev = LongCallEV(raw_pnl=1.0, days_held=10)
    spread = 1.0 * (SPREAD_HAIRCUT_BPS / 10_000.0)
    theta = 1.0 * (THETA_BLEED_PER_DAY_BPS * 10 / 10_000.0)
    assert ev.expected_value() == pytest.approx(1.0 - spread - theta)


def test_compute_long_call_ev_happy_path() -> None:
    ev = compute_long_call_ev(
        raw_pnl=2.0,
        days_held=15,
        notional_at_risk=1000.0,
        bankroll=100_000.0,
    )
    assert isinstance(ev, LongCallEV)
    assert ev.spread_haircut_bps == SPREAD_HAIRCUT_BPS
    assert ev.theta_bleed_per_day_bps == THETA_BLEED_PER_DAY_BPS


def test_compute_long_call_ev_rejects_zero_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_long_call_ev(
            raw_pnl=1.0,
            days_held=10,
            notional_at_risk=10.0,
            bankroll=0.0,
        )


def test_compute_long_call_ev_rejects_negative_days() -> None:
    with pytest.raises(ValueError, match="days_held must be non-negative"):
        compute_long_call_ev(
            raw_pnl=1.0,
            days_held=-1,
            notional_at_risk=10.0,
            bankroll=100_000.0,
        )


def test_compute_long_call_ev_rejects_oversized_notional() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        compute_long_call_ev(
            raw_pnl=1.0,
            days_held=10,
            notional_at_risk=5_000.0,  # 5% > 1.5% cap
            bankroll=100_000.0,
        )


# ---------------------------------------------------------------------------
# Job count + budget guards
# ---------------------------------------------------------------------------


def test_estimate_job_count_happy_path() -> None:
    assert estimate_job_count(n_param_rows=10, universe_size=4, n_folds=5) == 200


def test_estimate_job_count_rejects_negative() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        estimate_job_count(n_param_rows=-1, universe_size=4, n_folds=5)


def test_estimate_sweep_cost_happy_path() -> None:
    cost = estimate_sweep_cost_usd(n_jobs=10_000)
    assert cost == pytest.approx(10.0)


def test_estimate_sweep_cost_rejects_negative_jobs() -> None:
    with pytest.raises(ValueError, match="n_jobs must be non-negative"):
        estimate_sweep_cost_usd(n_jobs=-1)


def test_estimate_sweep_cost_rejects_negative_cost_per_job() -> None:
    with pytest.raises(ValueError, match="cost_per_job must be non-negative"):
        estimate_sweep_cost_usd(n_jobs=10, cost_per_job=-0.1)


def test_assert_within_budget_passes() -> None:
    # 39_000 jobs * $0.001 = $39 < $40
    assert_within_budget(39_000)


def test_assert_within_budget_rejects() -> None:
    # 50_000 * $0.001 = $50 > $40
    with pytest.raises(ValueError, match="exceeding budget"):
        assert_within_budget(50_000)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def test_safe_float_handles_garbage() -> None:
    assert math.isnan(_safe_float("abc"))
    assert math.isnan(_safe_float(None))
    assert _safe_float(2.5) == 2.5


def test_safe_float_rejects_inf() -> None:
    assert math.isnan(_safe_float(float("inf")))


def test_hit_rate_empty_returns_nan() -> None:
    assert math.isnan(_hit_rate(pd.Series([], dtype=float)))


def test_hit_rate_normal() -> None:
    s = pd.Series([0.1, -0.2, 0.3, -0.05])
    assert _hit_rate(s) == pytest.approx(0.5)


def test_profit_factor_empty_returns_nan() -> None:
    assert math.isnan(_profit_factor(pd.Series([], dtype=float)))


def test_profit_factor_no_loss_returns_inf() -> None:
    assert _profit_factor(pd.Series([0.1, 0.2, 0.3])) == math.inf


def test_profit_factor_no_loss_no_win_returns_nan() -> None:
    assert math.isnan(_profit_factor(pd.Series([0.0, 0.0])))


def test_profit_factor_normal() -> None:
    pf = _profit_factor(pd.Series([0.5, -0.25]))
    assert pf == pytest.approx(2.0)


def test_sharpe_empty_returns_nan() -> None:
    assert math.isnan(_sharpe(pd.Series([], dtype=float)))


def test_sharpe_zero_std_returns_nan() -> None:
    assert math.isnan(_sharpe(pd.Series([0.05, 0.05, 0.05])))


def test_sharpe_normal() -> None:
    s = pd.Series([0.01, -0.005, 0.015, -0.002, 0.008])
    val = _sharpe(s)
    assert math.isfinite(val)


def test_t_stat_too_few_samples_returns_nan() -> None:
    assert math.isnan(_t_stat(pd.Series([0.01])))


def test_t_stat_zero_std_returns_nan() -> None:
    assert math.isnan(_t_stat(pd.Series([0.01, 0.01, 0.01])))


def test_t_stat_normal() -> None:
    s = pd.Series([0.02, 0.03, 0.025, 0.018])
    assert _t_stat(s) > 0


def test_max_drawdown_empty_returns_nan() -> None:
    assert math.isnan(_max_drawdown(pd.Series([], dtype=float)))


def test_max_drawdown_normal() -> None:
    s = pd.Series([0.10, -0.20, 0.05])
    dd = _max_drawdown(s)
    assert dd > 0


def test_ev_empty_returns_nan() -> None:
    assert math.isnan(_ev(pd.Series([], dtype=float)))


def test_ev_normal() -> None:
    assert _ev(pd.Series([0.01, 0.02, 0.03])) == pytest.approx(0.02)


# ---------------------------------------------------------------------------
# evaluate_a2_gates
# ---------------------------------------------------------------------------


def _passing_returns() -> pd.Series:
    """A return series that clears all eight gates against the locked thresholds."""

    n = 200
    # Mean 1.0%, std small enough for high t-stat & Sharpe; max DD bounded.
    return pd.Series([0.01 if i % 4 != 0 else -0.003 for i in range(n)])


def test_evaluate_a2_passes_with_good_returns() -> None:
    rets = _passing_returns()
    is_rets = rets.iloc[:160].tolist()
    oos_rets = rets.iloc[160:].tolist()
    result = evaluate_a2_gates(
        rets, is_returns=is_rets, oos_returns=oos_rets
    )
    assert result.passed
    assert result.failing_gates() == ()


def test_evaluate_a2_fail_closed_without_oos_inputs() -> None:
    rets = _passing_returns()
    result = evaluate_a2_gates(rets)
    # OOS-IS gate fails closed
    assert "oos_is_ratio" in result.failing_gates()
    assert not result.passed


def test_evaluate_a2_fail_closed_when_is_sharpe_zero() -> None:
    rets = _passing_returns()
    is_rets = [0.0] * 50  # zero std → Sharpe NaN/0 → ratio fails closed
    oos_rets = rets.iloc[160:].tolist()
    result = evaluate_a2_gates(
        rets, is_returns=is_rets, oos_returns=oos_rets
    )
    assert "oos_is_ratio" in result.failing_gates()


def test_evaluate_a2_pf_inf_passes_pf_gate() -> None:
    """Pure-positive returns: PF=inf path."""

    rets = pd.Series([0.01] * 200)  # zero std → other gates fail, but
    # we only check the PF outcome's `observed` is inf.
    result = evaluate_a2_gates(rets)
    pf_outcome = next(o for o in result.outcomes if o.gate == "profit_factor")
    assert pf_outcome.observed == float("inf")
    assert pf_outcome.passed is True


def test_evaluate_a2_summary_carries_keys() -> None:
    rets = _passing_returns()
    result = evaluate_a2_gates(rets)
    expected = {
        "sharpe",
        "max_drawdown",
        "n_trades",
        "hit_rate",
        "profit_factor",
        "t_stat",
        "oos_is_ratio",
        "ev",
    }
    assert set(result.summary.keys()) == expected


def test_gate_outcome_to_dict_round_trip() -> None:
    out = GateOutcome(
        gate="x", passed=True, observed=1.0, threshold=0.5, note="n"
    )
    assert out.passed
    assert out.note == "n"


def test_gate_result_failing_gates_helper() -> None:
    res = GateResult(
        passed=False,
        outcomes=(
            GateOutcome(gate="a", passed=True, observed=1.0, threshold=0.5),
            GateOutcome(gate="b", passed=False, observed=0.0, threshold=0.5),
        ),
        summary={"x": 1.0},
    )
    assert res.failing_gates() == ("b",)
    payload = res.to_dict()
    assert payload["failing_gates"] == ["b"]
    assert payload["summary"] == {"x": 1.0}


# ---------------------------------------------------------------------------
# check_promotion + helpers
# ---------------------------------------------------------------------------


def _make_sweep_df(
    *,
    n_rows: int = 2,
    folds: int = 5,
    pnl: float = 0.005,
    trades_per_fold: int = 40,
) -> pd.DataFrame:
    records = []
    for i in range(n_rows):
        params_key = json.dumps(
            {"strategy": f"s{i}", "delta_band": "0_55_65"}, sort_keys=True
        )
        for f in range(folds):
            for t in range(trades_per_fold):
                records.append(
                    {
                        "params": params_key,
                        "fold_start": f"2024-{f + 1:02d}-01",
                        "pnl": pnl + 0.0001 * t,
                        "symbol": "AAPL",
                    }
                )
    return pd.DataFrame.from_records(records)


def test_check_promotion_empty_df() -> None:
    decision = check_promotion(pd.DataFrame())
    assert decision.passed is False
    assert decision.n_param_rows == 0
    assert decision.best_row is None
    assert decision.best_gate_result is None


def test_check_promotion_missing_params_column() -> None:
    df = pd.DataFrame({"foo": [1, 2, 3]})
    decision = check_promotion(df)
    assert decision.passed is False
    assert decision.n_param_rows == 0


def test_check_promotion_runs_per_row_and_fail_closed() -> None:
    df = _make_sweep_df(n_rows=3)
    decision = check_promotion(df)
    # Synthetic flat pnl will fail several gates → fail-closed verdict.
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
                "symbol": "AAPL",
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


def test_aggregate_returns_handles_missing_key() -> None:
    df = _make_sweep_df(n_rows=1)
    series = _aggregate_returns_for_row(df, "no-such-key")
    assert series.empty


def test_split_is_oos_handles_missing_key() -> None:
    df = _make_sweep_df(n_rows=1)
    is_, oos_ = _split_is_oos(df, "no-such-key")
    assert is_ == [] and oos_ == []


def test_split_is_oos_single_fold_returns_all_in_is() -> None:
    """A row with one unique fold_start sends everything to IS, OOS empty."""

    records = [
        {
            "params": "k",
            "fold_start": "2024-01-01",
            "pnl": 0.01,
            "symbol": "AAPL",
        },
        {
            "params": "k",
            "fold_start": "2024-01-01",
            "pnl": 0.02,
            "symbol": "AAPL",
        },
    ]
    df = pd.DataFrame.from_records(records)
    is_, oos_ = _split_is_oos(df, "k")
    assert oos_ == []
    assert len(is_) == 2


def test_split_is_oos_normal() -> None:
    df = _make_sweep_df(n_rows=1, folds=5)
    key = df["params"].iloc[0]
    is_, oos_ = _split_is_oos(df, key)
    # 5 folds → cutoff round(5*0.8)=4, so 4 IS folds, 1 OOS fold.
    assert len(is_) == 4 * 40
    assert len(oos_) == 1 * 40


def test_check_promotion_passes_with_synthesised_winning_row() -> None:
    """Drive the ``n_passed += 1`` branch."""

    n = 200
    records = []
    params_key = json.dumps({"strategy": "s0"}, sort_keys=True)
    for f in range(8):
        for t in range(n // 8):
            records.append(
                {
                    "params": params_key,
                    "fold_start": f"2024-{f + 1:02d}-01",
                    "pnl": 0.012 if t % 4 != 0 else -0.003,
                    "symbol": "AAPL",
                }
            )
    df = pd.DataFrame.from_records(records)
    decision = check_promotion(df)
    # The synthesised tape clears the eight gates against the locked
    # thresholds; this is the n_passed > 0 path.
    assert decision.passed is True
    assert decision.n_param_rows_passed == 1


def test_check_promotion_zero_rows_with_params_column() -> None:
    df = pd.DataFrame({"params": [], "fold_start": [], "pnl": []})
    decision = check_promotion(df)
    assert decision.passed is False
    assert decision.best_row is None
    assert decision.best_gate_result is None


# ---------------------------------------------------------------------------
# Quarter-Kelly sizing
# ---------------------------------------------------------------------------


def test_quarter_kelly_happy_path() -> None:
    # full Kelly = 0.6 - 0.4/2 = 0.4; quarter = 0.1
    assert quarter_kelly_fraction(win_rate=0.6, r_multiple=2.0) == pytest.approx(0.1)


def test_quarter_kelly_clipped_at_floor() -> None:
    # negative full Kelly clips to KELLY_FLOOR (0.0)
    assert quarter_kelly_fraction(win_rate=0.40, r_multiple=1.0) == KELLY_FLOOR


def test_quarter_kelly_clipped_at_ceiling() -> None:
    # win_rate ~ 1.0 and large r_multiple drives raw Kelly above
    # 4 * KELLY_CEILING = 1.0, so the quarter-Kelly clips to KELLY_CEILING.
    f = quarter_kelly_fraction(win_rate=1.0, r_multiple=10.0)
    assert f == KELLY_CEILING


def test_quarter_kelly_rejects_bad_winrate() -> None:
    with pytest.raises(ValueError, match="win_rate"):
        quarter_kelly_fraction(win_rate=1.5, r_multiple=2.0)


def test_quarter_kelly_rejects_zero_r() -> None:
    with pytest.raises(ValueError, match="r_multiple"):
        quarter_kelly_fraction(win_rate=0.6, r_multiple=0.0)
