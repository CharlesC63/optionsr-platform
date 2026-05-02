"""Sleeve-QB (Quality Breakout) research module tests.

Targets 100% line + branch coverage on
``libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_qb.py``.
"""

from __future__ import annotations

import json
import math
from typing import Any

import pandas as pd
import pytest
from optionsr_compute.eight_gate import GateThresholds
from optionsr_compute.sleeves import sleeve_qb
from optionsr_compute.sleeves.sleeve_qb import (
    DEFAULT_UNIVERSE_SIZE,
    MIN_UNIVERSE_SIZE,
    PER_NAME_HARD_CAP_USD,
    QUALITY_EPS_STABILITY_CEILINGS,
    QUALITY_FCF_MARGIN_FLOORS,
    QUALITY_NET_DEBT_TO_EBITDA_CEILINGS,
    QUALITY_ROIC_FLOORS,
    QUALITY_TIERS,
    QUARTER_KELLY_NOTIONAL_CAP,
    SLEEVE_QB_HIT_RATE_FLOOR,
    SLEEVE_QB_MAX_DD_CEILING,
    SLEEVE_QB_MIN_TRADES,
    SLEEVE_QB_PROFIT_FACTOR_FLOOR,
    SLEEVE_QB_SHARPE_FLOOR,
    TARGET_GRID_SIZE,
    BreakoutEV,
    PromotionDecision,
    QualityScreenRow,
    build_param_grid,
    build_universe,
    check_promotion,
    compute_breakout_ev,
    quality_passes,
    sleeve_qb_thresholds,
)

# ---------------------------------------------------------------------------
# Param grid + universe
# ---------------------------------------------------------------------------


def test_param_grid_size_within_target() -> None:
    grid = build_param_grid()
    assert len(grid) > 0
    assert len(grid) <= TARGET_GRID_SIZE


def test_param_grid_rows_have_expected_keys() -> None:
    grid = build_param_grid()
    expected_keys = {
        "consolidation_lookback",
        "breakout_threshold",
        "volume_filter",
        "iv_rank_band",
        "option_structure",
        "dte",
        "profit_target",
        "stop",
        "time_stop",
        "quality_tier",
    }
    for row in grid:
        assert set(row.keys()) == expected_keys
        assert row["time_stop"] < row["dte"]
        assert row["quality_tier"] in QUALITY_TIERS


def test_param_grid_excludes_dominated_pairings() -> None:
    grid = build_param_grid()
    for row in grid:
        # bare close-above + 1.25x volume is dominated and pruned
        assert not (
            row["breakout_threshold"] == "close_above_n_high" and row["volume_filter"] < 1.50
        )
        # otm 5d call with bare threshold is pruned
        assert not (
            row["option_structure"] == "otm_long_call_5d"
            and row["breakout_threshold"] == "close_above_n_high"
        )
        # 60-day base + bare threshold is pruned
        assert not (
            row["consolidation_lookback"] == 60
            and row["breakout_threshold"] == "close_above_n_high"
        )
        # otm 5d + wide IV band pruned
        assert not (
            row["option_structure"] == "otm_long_call_5d" and row["iv_rank_band"] == (40, 80)
        )
        # ATR-1.0 + 50% target undersizes right tail
        assert not (
            row["breakout_threshold"] == "close_above_n_high_atr_1_0"
            and row["profit_target"] == 0.50
        )
        # ema20 break stop incompatible with 60-day base
        assert not (row["stop"] == "ema20_break" and row["consolidation_lookback"] == 60)
        # trailing-ATR + 5-day stop is redundant
        assert not (row["stop"] == "trailing_atr_2" and row["time_stop"] == 5)
        # 100% target on 5-wide vertical is pruned
        assert not (row["profit_target"] >= 1.00 and row["option_structure"].endswith("_5w"))
        # strict tier never paired with the bare close-above threshold
        assert not (
            row["quality_tier"] == "strict" and row["breakout_threshold"] == "close_above_n_high"
        )
        # lenient tier never paired with the strictest ATR-1.0 threshold
        assert not (
            row["quality_tier"] == "lenient"
            and row["breakout_threshold"] == "close_above_n_high_atr_1_0"
        )


def test_param_grid_jobs_under_modal_cap() -> None:
    """Grid x universe x folds must stay under the locked 50K Modal cap."""
    grid = build_param_grid()
    universe = build_universe()
    n_jobs = len(grid) * len(universe) * 5
    assert n_jobs <= 50_000


def test_build_universe_default_static_list() -> None:
    universe = build_universe()
    assert len(universe) == DEFAULT_UNIVERSE_SIZE
    assert "AAPL" in universe
    assert "MSFT" in universe
    assert all(isinstance(s, str) for s in universe)


def _ok_quality(symbol: str, *, count: int, vol: float) -> QualityScreenRow:
    """Helper — row that clears all moderate-tier quality thresholds."""
    return QualityScreenRow(
        symbol=symbol,
        avg_daily_volume=vol,
        atr_relative_breakout_count_252d=count,
        fcf_margin=0.20,
        net_debt_to_ebitda=1.5,
        roic=0.20,
        eps_stability=0.10,
    )


def test_build_universe_with_screen_orders_by_count_then_volume() -> None:
    screen = [
        _ok_quality("ALPHA", count=10, vol=1e6),
        _ok_quality("BETA", count=10, vol=2e6),
        _ok_quality("GAMMA", count=20, vol=5e6),
    ] + [_ok_quality(f"FILL{i}", count=1, vol=1e5) for i in range(MIN_UNIVERSE_SIZE)]
    out = build_universe(size=3, quality_screen=screen)
    assert out[0] == "GAMMA"
    assert out[1] == "BETA"
    assert out[2] == "ALPHA"


def test_build_universe_filters_non_optionable_and_corp_action() -> None:
    drop_optionable = QualityScreenRow(
        symbol="DROPME",
        avg_daily_volume=1e9,
        atr_relative_breakout_count_252d=99,
        fcf_margin=0.30,
        net_debt_to_ebitda=0.5,
        roic=0.25,
        eps_stability=0.05,
        optionable=False,
    )
    drop_corp_action = QualityScreenRow(
        symbol="ALSODROP",
        avg_daily_volume=1e9,
        atr_relative_breakout_count_252d=99,
        fcf_margin=0.30,
        net_debt_to_ebitda=0.5,
        roic=0.25,
        eps_stability=0.05,
        has_corp_action_in_window=True,
    )
    fillers = [_ok_quality(f"OK{i}", count=2, vol=1e5 + i) for i in range(MIN_UNIVERSE_SIZE)]
    screen = [drop_optionable, drop_corp_action, *fillers]
    out = build_universe(size=MIN_UNIVERSE_SIZE, quality_screen=screen)
    assert "DROPME" not in out
    assert "ALSODROP" not in out


def test_build_universe_filters_quality_failures() -> None:
    """A row that passes lenient but fails moderate must be dropped at moderate."""
    only_lenient = QualityScreenRow(
        symbol="LENONLY",
        avg_daily_volume=1e9,
        atr_relative_breakout_count_252d=99,
        fcf_margin=0.07,  # passes lenient (0.06), fails moderate (0.12)
        net_debt_to_ebitda=3.0,
        roic=0.09,
        eps_stability=0.50,
    )
    fillers = [_ok_quality(f"OK{i}", count=2, vol=1e5 + i) for i in range(MIN_UNIVERSE_SIZE)]
    screen = [only_lenient, *fillers]
    out_moderate = build_universe(size=MIN_UNIVERSE_SIZE, quality_screen=screen)
    assert "LENONLY" not in out_moderate
    out_lenient = build_universe(size=MIN_UNIVERSE_SIZE, quality_screen=screen, tier="lenient")
    assert "LENONLY" in out_lenient


def test_build_universe_raises_when_eligible_below_minimum() -> None:
    short_screen = [_ok_quality(f"X{i}", count=1, vol=1e5) for i in range(MIN_UNIVERSE_SIZE - 1)]
    with pytest.raises(ValueError, match="universe collapsed"):
        build_universe(quality_screen=short_screen)


def test_build_universe_unknown_tier_raises() -> None:
    fillers = [_ok_quality(f"OK{i}", count=2, vol=1e5) for i in range(MIN_UNIVERSE_SIZE)]
    with pytest.raises(ValueError, match="unknown quality tier"):
        build_universe(quality_screen=fillers, tier="extreme")


# ---------------------------------------------------------------------------
# quality_passes
# ---------------------------------------------------------------------------


def test_quality_passes_clears_moderate_tier() -> None:
    assert quality_passes(
        fcf_margin=0.15,
        net_debt_to_ebitda=1.5,
        roic=0.15,
        eps_stability=0.20,
        tier="moderate",
    )


@pytest.mark.parametrize(
    ("kwargs"),
    [
        {"fcf_margin": 0.05},
        {"net_debt_to_ebitda": 5.0},
        {"roic": 0.04},
        {"eps_stability": 0.90},
    ],
)
def test_quality_passes_fails_when_one_metric_out_of_band(kwargs: dict[str, float]) -> None:
    base = {
        "fcf_margin": 0.20,
        "net_debt_to_ebitda": 1.0,
        "roic": 0.20,
        "eps_stability": 0.10,
        "tier": "moderate",
    }
    base.update(kwargs)
    assert quality_passes(**base) is False  # type: ignore[arg-type]


def test_quality_passes_unknown_tier_raises() -> None:
    with pytest.raises(ValueError, match="unknown quality tier"):
        quality_passes(
            fcf_margin=0.5,
            net_debt_to_ebitda=0.0,
            roic=0.5,
            eps_stability=0.0,
            tier="bogus",
        )


def test_quality_thresholds_are_monotone_strict_to_lenient() -> None:
    """Strict tier must be at least as strict as moderate; moderate at least as strict as lenient."""
    assert (
        QUALITY_FCF_MARGIN_FLOORS["strict"]
        >= QUALITY_FCF_MARGIN_FLOORS["moderate"]
        >= QUALITY_FCF_MARGIN_FLOORS["lenient"]
    )
    assert (
        QUALITY_NET_DEBT_TO_EBITDA_CEILINGS["strict"]
        <= QUALITY_NET_DEBT_TO_EBITDA_CEILINGS["moderate"]
        <= QUALITY_NET_DEBT_TO_EBITDA_CEILINGS["lenient"]
    )
    assert (
        QUALITY_ROIC_FLOORS["strict"]
        >= QUALITY_ROIC_FLOORS["moderate"]
        >= QUALITY_ROIC_FLOORS["lenient"]
    )
    assert (
        QUALITY_EPS_STABILITY_CEILINGS["strict"]
        <= QUALITY_EPS_STABILITY_CEILINGS["moderate"]
        <= QUALITY_EPS_STABILITY_CEILINGS["lenient"]
    )


# ---------------------------------------------------------------------------
# Thresholds + EV
# ---------------------------------------------------------------------------


def test_sleeve_qb_thresholds_match_locked_constants() -> None:
    th = sleeve_qb_thresholds()
    assert th.hit_rate_floor == SLEEVE_QB_HIT_RATE_FLOOR
    assert th.profit_factor_floor == SLEEVE_QB_PROFIT_FACTOR_FLOOR
    assert th.sharpe_floor == SLEEVE_QB_SHARPE_FLOOR
    assert th.max_dd_ceiling == SLEEVE_QB_MAX_DD_CEILING
    assert th.min_trades == SLEEVE_QB_MIN_TRADES


def test_breakout_ev_dataclass_default_constants() -> None:
    ev = BreakoutEV(raw_pnl=100.0, win_probability=0.5)
    assert ev.bid_ask_half_spread_bps == sleeve_qb.DEFAULT_BID_ASK_HALF_SPREAD_BPS
    assert ev.commission_per_contract_usd == sleeve_qb.DEFAULT_COMMISSION_PER_CONTRACT_USD
    assert ev.contracts == 1
    assert ev.notional_per_contract == 100.0


def test_breakout_ev_expected_value_subtracts_frictions() -> None:
    ev = BreakoutEV(
        raw_pnl=200.0,
        win_probability=1.0,
        bid_ask_half_spread_bps=50.0,
        commission_per_contract_usd=1.0,
        contracts=2,
        notional_per_contract=100.0,
    )
    # gross_notional = 200, spread_cost = 200 * 0.005 * 2 = 2.0
    # commission = 2 * 1 * 2 = 4.0; win path = 200 - 2 - 4 = 194.0
    assert math.isclose(ev.expected_value(), 194.0)


def test_breakout_ev_expected_value_loss_path() -> None:
    ev = BreakoutEV(
        raw_pnl=200.0,
        win_probability=0.0,
        bid_ask_half_spread_bps=0.0,
        commission_per_contract_usd=0.0,
    )
    assert math.isclose(ev.expected_value(), -100.0)


def test_compute_breakout_ev_enforces_quarter_kelly_cap() -> None:
    bankroll = 10_000.0
    over_cap = bankroll * (QUARTER_KELLY_NOTIONAL_CAP + 0.005)
    with pytest.raises(ValueError, match="exceeds"):
        compute_breakout_ev(
            raw_pnl=100.0,
            win_probability=0.5,
            notional_at_risk=over_cap,
            bankroll=bankroll,
        )


def test_compute_breakout_ev_enforces_per_name_hard_cap() -> None:
    bankroll = 10_000_000.0
    with pytest.raises(ValueError, match="per-name hard cap"):
        compute_breakout_ev(
            raw_pnl=100.0,
            win_probability=0.5,
            notional_at_risk=PER_NAME_HARD_CAP_USD + 1.0,
            bankroll=bankroll,
        )


def test_compute_breakout_ev_rejects_non_positive_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_breakout_ev(
            raw_pnl=10.0,
            win_probability=0.5,
            notional_at_risk=1.0,
            bankroll=0.0,
        )


def test_compute_breakout_ev_rejects_out_of_range_probability() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_breakout_ev(
            raw_pnl=10.0,
            win_probability=1.5,
            notional_at_risk=10.0,
            bankroll=10_000.0,
        )


def test_compute_breakout_ev_returns_breakout_ev_instance() -> None:
    ev = compute_breakout_ev(
        raw_pnl=100.0,
        win_probability=0.5,
        notional_at_risk=200.0,
        bankroll=100_000.0,
        contracts=3,
        notional_per_contract=100.0,
        bid_ask_half_spread_bps=10.0,
        commission_per_contract_usd=0.50,
    )
    assert isinstance(ev, BreakoutEV)
    assert ev.contracts == 3
    assert ev.bid_ask_half_spread_bps == 10.0


# ---------------------------------------------------------------------------
# check_promotion
# ---------------------------------------------------------------------------


def _fake_sweep_df(
    *,
    n_rows_per_param: int = 60,
    pnl_mean: float = 0.001,
    pnl_std: float = 0.012,
    n_params: int = 2,
    seed: int = 0,
) -> pd.DataFrame:
    import numpy as np

    rng = np.random.default_rng(seed)
    folds = ["2024-01-01", "2024-04-01", "2024-07-01"]
    rows: list[dict[str, Any]] = []
    for p in range(n_params):
        params_key = json.dumps({"row": p}, sort_keys=True)
        for i in range(n_rows_per_param):
            fold = folds[i % len(folds)]
            rows.append(
                {
                    "symbol": f"SYM{i % 5}",
                    "sleeve": "QB",
                    "fold_start": fold,
                    "fold_end": "2024-12-31",
                    "params": params_key,
                    "n_trades": 50,
                    "sharpe": 0.8,
                    "hit_rate": 0.5,
                    "pnl": float(rng.normal(pnl_mean, pnl_std)),
                    "max_dd": 0.05,
                    "kernel_version": "0.0.1-synthetic",
                }
            )
    return pd.DataFrame.from_records(rows)


def test_check_promotion_empty_df_returns_failed_zero_rows() -> None:
    decision = check_promotion(pd.DataFrame())
    assert decision.passed is False
    assert decision.n_param_rows == 0
    assert decision.n_param_rows_passed == 0
    assert decision.best_row is None
    assert decision.best_gate_result is None


def test_check_promotion_missing_params_column_fails_closed() -> None:
    decision = check_promotion(pd.DataFrame({"pnl": [1.0, 2.0]}))
    assert decision.passed is False
    assert decision.n_param_rows == 0


def test_check_promotion_synthetic_kernel_fails_closed() -> None:
    df = _fake_sweep_df()
    decision = check_promotion(df)
    assert decision.passed is False
    assert decision.n_param_rows == 2
    assert decision.n_param_rows_passed == 0
    assert decision.best_row is not None
    assert decision.best_gate_result is not None
    assert len(decision.failing_summary) > 0


def test_check_promotion_passes_with_loose_thresholds_and_extras() -> None:
    df = _fake_sweep_df(pnl_mean=0.05, pnl_std=0.005, n_rows_per_param=200)
    th = GateThresholds(
        hit_rate_floor=0.0,
        profit_factor_floor=0.0,
        sharpe_floor=0.0,
        max_dd_ceiling=1.0,
        min_trades=1,
        param_robustness_k=0,
        param_robustness_n=1,
        regime_sharpe_floor=-1e6,
    )
    perturbations = {json.dumps({"row": p}, sort_keys=True): [1.0] for p in range(2)}
    regimes = {json.dumps({"row": p}, sort_keys=True): {"bull": 1.0} for p in range(2)}
    decision = check_promotion(
        df,
        thresholds=th,
        perturbation_returns_by_row=perturbations,
        regime_sharpes_by_row=regimes,
    )
    assert decision.passed is True
    assert decision.n_param_rows_passed >= 1


def test_check_promotion_handles_unparseable_params_key() -> None:
    df = _fake_sweep_df()
    df = df.copy()
    df["params"] = "not-json"
    decision = check_promotion(df)
    assert decision.best_row == {"params": "not-json"}


def test_promotion_decision_to_dict_round_trip() -> None:
    df = _fake_sweep_df()
    decision = check_promotion(df)
    payload = decision.to_dict()
    assert payload["passed"] is False
    assert payload["n_param_rows"] == 2
    assert "failing_summary" in payload
    assert "best_row" in payload
    assert "best_gate_result" in payload


def test_promotion_decision_to_dict_minimal_when_empty() -> None:
    decision = PromotionDecision(
        passed=False,
        n_param_rows=0,
        n_param_rows_passed=0,
        best_row=None,
        best_gate_result=None,
    )
    payload = decision.to_dict()
    assert payload == {
        "passed": False,
        "n_param_rows": 0,
        "n_param_rows_passed": 0,
        "failing_summary": {},
    }


# ---------------------------------------------------------------------------
# Internal helpers — coverage for missing-key / empty paths
# ---------------------------------------------------------------------------


def test_aggregate_returns_for_row_handles_missing_key() -> None:
    df = _fake_sweep_df()
    series = sleeve_qb._aggregate_returns_for_row(df, "missing-key")
    assert series.empty


def test_fold_returns_handles_missing_key() -> None:
    df = _fake_sweep_df()
    folds = sleeve_qb._fold_returns(df, "missing-key")
    assert folds == []


def test_safe_sharpe_zero_std_returns_zero() -> None:
    series = pd.Series([1.0, 1.0, 1.0])
    assert sleeve_qb._safe_sharpe(series) == 0.0


def test_safe_sharpe_empty_series_returns_zero() -> None:
    assert sleeve_qb._safe_sharpe(pd.Series([], dtype=float)) == 0.0


def test_regime_sharpes_for_row_handles_missing_key() -> None:
    df = _fake_sweep_df()
    out = sleeve_qb._regime_sharpes_for_row(df, "missing-key")
    assert out == {}


def test_regime_sharpes_for_row_returns_per_fold() -> None:
    df = _fake_sweep_df()
    params_key = json.dumps({"row": 0}, sort_keys=True)
    out = sleeve_qb._regime_sharpes_for_row(df, params_key)
    assert len(out) >= 1
    for key in out:
        assert key.startswith("fold_")


def test_module_exports_locked_constants() -> None:
    assert "SLEEVE_QB_HIT_RATE_FLOOR" in sleeve_qb.__all__
    assert "SLEEVE_QB_OOS_IS_RATIO_FLOOR" in sleeve_qb.__all__
    assert "SLEEVE_QB_T_STAT_FLOOR" in sleeve_qb.__all__
    assert "QUALITY_TIERS" in sleeve_qb.__all__
    assert "quality_passes" in sleeve_qb.__all__


def test_is_combo_viable_rejects_time_stop_at_or_above_dte() -> None:
    combo = {
        "consolidation_lookback": 20,
        "breakout_threshold": "close_above_n_high_atr_0_5",
        "volume_filter": 1.50,
        "iv_rank_band": (20, 60),
        "option_structure": "atm_long_call",
        "dte": 5,
        "profit_target": 0.50,
        "stop": "p50",
        "time_stop": 5,
        "quality_tier": "moderate",
    }
    assert sleeve_qb._is_combo_viable(combo) is False


def test_is_combo_viable_rejects_strict_with_bare_threshold() -> None:
    combo = {
        "consolidation_lookback": 40,
        "breakout_threshold": "close_above_n_high",
        "volume_filter": 2.00,
        "iv_rank_band": (30, 70),
        "option_structure": "atm_long_call",
        "dte": 30,
        "profit_target": 0.75,
        "stop": "p75",
        "time_stop": 5,
        "quality_tier": "strict",
    }
    assert sleeve_qb._is_combo_viable(combo) is False


def test_is_combo_viable_rejects_lenient_with_atr_1_0_threshold() -> None:
    combo = {
        "consolidation_lookback": 40,
        "breakout_threshold": "close_above_n_high_atr_1_0",
        "volume_filter": 1.50,
        "iv_rank_band": (30, 70),
        "option_structure": "atm_long_call",
        "dte": 30,
        "profit_target": 0.75,
        "stop": "p75",
        "time_stop": 5,
        "quality_tier": "lenient",
    }
    assert sleeve_qb._is_combo_viable(combo) is False


def test_param_grid_short_circuits_when_below_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sleeve_qb, "TARGET_GRID_SIZE", 100_000)
    grid = build_param_grid()
    assert len(grid) <= 100_000


def test_check_promotion_internal_unreachable_best_row_guard() -> None:
    decision = PromotionDecision(
        passed=False,
        n_param_rows=5,
        n_param_rows_passed=0,
        best_row=None,
        best_gate_result=None,
        failing_summary={"sharpe": 5},
    )
    assert decision.best_row is None
    payload = decision.to_dict()
    assert "best_row" not in payload
