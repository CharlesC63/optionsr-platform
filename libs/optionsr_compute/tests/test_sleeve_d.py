"""Unit tests for ``optionsr_compute.sleeves.sleeve_d`` — 100% coverage target."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from optionsr_compute.eight_gate import GateThresholds
from optionsr_compute.sleeves.sleeve_d import (
    ASSIGNMENT_RISK_BPS,
    DEFAULT_UNIVERSE_SIZE,
    MIN_UNIVERSE_SIZE,
    NOTIONAL_RISK_CAP,
    SLEEVE_D_MAX_DD_CEILING,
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
    sleeve_d_thresholds,
)

# ---------------------------------------------------------------------------
# build_param_grid + viability filter
# ---------------------------------------------------------------------------


def test_build_param_grid_size_in_target_band() -> None:
    rows = build_param_grid()
    # The §2.7 plan calls for "~200" viable combos. Anything in [100, 400]
    # is healthy; tighter gives a binding regression on filter logic.
    assert 100 <= len(rows) <= 400


def test_build_param_grid_carries_all_keys() -> None:
    rows = build_param_grid()
    expected_keys = {
        "strategy",
        "iv_rank_floor",
        "dte_entry",
        "delta_target",
        "short_delta",
        "profit_target",
        "stop",
        "roll",
        "regime_filter",
    }
    assert all(set(r.keys()) == expected_keys for r in rows)


def test_viability_filter_kills_strangle_pt25() -> None:
    combo = {
        "strategy": "short_strangle_1sigma",
        "profit_target": 0.25,
        "stop": "2x_credit",
        "iv_rank_floor": 50,
        "dte_entry": 30,
        "delta_target": 0.15,
        "short_delta": 0.15,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_strangle_full_credit_stop() -> None:
    combo = {
        "strategy": "short_strangle_1sigma",
        "profit_target": 0.50,
        "stop": "full_credit",
        "iv_rank_floor": 50,
        "dte_entry": 30,
        "delta_target": 0.15,
        "short_delta": 0.15,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_no_regime() -> None:
    """§2.7 requires chop/low-trend filter; regime=none is DOA."""

    combo = {
        "strategy": "iron_condor_10w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 70,
        "dte_entry": 30,
        "delta_target": 0.15,
        "short_delta": 0.15,
        "roll": "none",
        "regime_filter": "none",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_low_ivr_floor() -> None:
    """§2.7 requires IVP ≥ 40 (we snap to floor 50)."""

    combo = {
        "strategy": "short_put_vertical_5w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 30,
        "dte_entry": 30,
        "delta_target": 0.15,
        "short_delta": 0.15,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_high_delta_low_ivr() -> None:
    combo = {
        "strategy": "short_put_vertical_5w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 50,
        "dte_entry": 30,
        "delta_target": 0.30,
        "short_delta": 0.30,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_strangle_thin_delta() -> None:
    combo = {
        "strategy": "short_strangle_1sigma",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 70,
        "dte_entry": 30,
        "delta_target": 0.10,
        "short_delta": 0.10,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_condor_thin_delta_mid_ivr() -> None:
    combo = {
        "strategy": "iron_condor_10w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 50,
        "dte_entry": 30,
        "delta_target": 0.10,
        "short_delta": 0.10,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_iron_condor_high_delta() -> None:
    combo = {
        "strategy": "iron_condor_10w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 50,
        "dte_entry": 30,
        "delta_target": 0.30,
        "short_delta": 0.30,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_kills_dte21_roll21() -> None:
    combo = {
        "strategy": "short_put_vertical_5w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 50,
        "dte_entry": 21,
        "delta_target": 0.15,
        "short_delta": 0.15,
        "roll": "roll_at_21dte",
        "regime_filter": "chop_only",
    }
    assert not _is_combo_viable(combo)


def test_viability_filter_passes_clean_combo() -> None:
    combo = {
        "strategy": "short_put_vertical_5w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 50,
        "dte_entry": 30,
        "delta_target": 0.15,
        "short_delta": 0.15,
        "roll": "none",
        "regime_filter": "chop_only",
    }
    assert _is_combo_viable(combo)


def test_viability_filter_passes_high_delta_high_ivr() -> None:
    """0.30 delta clears when IVP floor is 70 (rich enough credit)."""

    combo = {
        "strategy": "short_call_vertical_5w",
        "profit_target": 0.50,
        "stop": "2x_credit",
        "iv_rank_floor": 70,
        "dte_entry": 30,
        "delta_target": 0.30,
        "short_delta": 0.30,
        "roll": "none",
        "regime_filter": "chop_only",
    }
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
    ]
    # Need ≥ MIN_UNIVERSE_SIZE eligible names — pad with synthetic ones.
    pad = [IVRankRow(symbol=f"P{i:02d}", iv_rank=float(20 + i)) for i in range(MIN_UNIVERSE_SIZE)]
    out = build_universe(size=3, iv_rank_lookup=rows + pad)
    # Sorted desc by iv_rank, optionable + no corp action only
    assert out[0] == "B"  # 90
    assert "D" not in out
    assert "E" not in out


def test_build_universe_raises_on_collapse() -> None:
    rows = [IVRankRow(symbol="A", iv_rank=99.0)]
    with pytest.raises(ValueError, match="universe collapsed"):
        build_universe(iv_rank_lookup=rows)


# ---------------------------------------------------------------------------
# Thresholds carve-out
# ---------------------------------------------------------------------------


def test_sleeve_d_thresholds_carveout() -> None:
    th = sleeve_d_thresholds()
    assert isinstance(th, GateThresholds)
    assert th.max_dd_ceiling == SLEEVE_D_MAX_DD_CEILING == 0.18
    # Other gates unchanged
    assert th.hit_rate_floor == 0.50
    assert th.profit_factor_floor == 1.20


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


def test_compute_short_premium_ev_rejects_negative_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=10.0,
            bankroll=0.0,
        )


def test_compute_short_premium_ev_rejects_oversized_notional() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=0.7,
            notional_at_risk=5_000.0,
            bankroll=100_000.0,  # 5% > 1.5% cap
        )


def test_compute_short_premium_ev_rejects_bad_winprob() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_short_premium_ev(
            raw_credit=1.0,
            expected_max_loss=3.0,
            win_probability=1.5,
            notional_at_risk=10.0,
            bankroll=100_000.0,
        )


def test_notional_risk_cap_constant_locked() -> None:
    assert NOTIONAL_RISK_CAP == 0.015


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
    # Synthetic flat pnl will fail several gates → fail-closed verdict
    assert decision.best_row is not None
    assert decision.best_gate_result is not None
    # to_dict() round-trip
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
    """Construct a sweep with returns that should pass gates 1-7.

    Because gates 6 and 8 require ``perturbation_returns`` and
    ``regime_sharpes`` respectively (not provided by the sweep DataFrame),
    real gate-passing is rare. We only verify the call shape; a passed=
    True path is exercised by a higher-level integration test.
    """
    df = _make_sweep_df(n_rows=1, pnl_per_row=0.02, folds=10)
    decision = check_promotion(df)
    assert decision.best_row is not None


def test_check_promotion_with_full_inputs_passes() -> None:
    """Drive the ``n_passed += 1`` branch with full gate-6/8 inputs."""

    # Build a synthetic sweep with varied pnl so Sharpe is finite.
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
    """A params column with zero rows exercises the best_row_key=None branch."""

    df = pd.DataFrame({"params": [], "fold_start": [], "pnl": []})
    decision = check_promotion(df)
    assert decision.passed is False
    assert decision.best_row is None
    assert decision.best_gate_result is None
