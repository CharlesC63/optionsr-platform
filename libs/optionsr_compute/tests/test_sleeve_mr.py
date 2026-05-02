"""Unit tests for ``optionsr_compute.sleeves.sleeve_mr`` — 100% coverage target."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from optionsr_compute.eight_gate import GateThresholds
from optionsr_compute.sleeves.sleeve_mr import (
    DEFAULT_UNIVERSE_SIZE,
    MAX_UNIVERSE_ADX,
    MIN_UNIVERSE_SIZE,
    NOTIONAL_RISK_CAP,
    SLEEVE_MR_HIT_RATE_FLOOR,
    SLEEVE_MR_MAX_DD_CEILING,
    SLEEVE_MR_MIN_TRADES,
    SLEEVE_MR_PROFIT_FACTOR_FLOOR,
    SLEEVE_MR_SHARPE_FLOOR,
    LongPremiumEV,
    PromotionDecision,
    RangeBoundRow,
    _aggregate_returns_for_row,
    _fold_returns,
    _is_combo_viable,
    build_param_grid,
    build_universe,
    check_promotion,
    compute_long_premium_ev,
    sleeve_mr_thresholds,
)

# ---------------------------------------------------------------------------
# Constants — pin the §3.6 carve-out values
# ---------------------------------------------------------------------------


def test_constants_locked_to_spec() -> None:
    assert SLEEVE_MR_MAX_DD_CEILING == 0.15
    assert SLEEVE_MR_HIT_RATE_FLOOR == 0.45
    assert SLEEVE_MR_PROFIT_FACTOR_FLOOR == 1.4
    assert SLEEVE_MR_SHARPE_FLOOR == 1.0
    assert SLEEVE_MR_MIN_TRADES == 150
    assert NOTIONAL_RISK_CAP == 0.02
    assert MAX_UNIVERSE_ADX == 25.0
    assert DEFAULT_UNIVERSE_SIZE == 30
    assert MIN_UNIVERSE_SIZE == 25


# ---------------------------------------------------------------------------
# build_param_grid + viability filter
# ---------------------------------------------------------------------------


def _baseline_combo() -> dict[str, object]:
    return {
        "strategy": "long_put",
        "rsi_period": 14,
        "rsi_thresholds": (30.0, 70.0),
        "z_window": 20,
        "z_threshold": 2.0,
        "adx_max": 20.0,
        "iv_rank_band": "low",
        "dte": 14,
        "delta": 0.50,
        "exit_rule": "vwap_snapback",
    }


def test_build_param_grid_size_in_target_band() -> None:
    rows = build_param_grid()
    assert 150 <= len(rows) <= 400


def test_build_param_grid_carries_all_keys() -> None:
    rows = build_param_grid()
    expected_keys = {
        "strategy",
        "rsi_period",
        "rsi_thresholds",
        "z_window",
        "z_threshold",
        "adx_max",
        "iv_rank_band",
        "dte",
        "delta",
        "exit_rule",
    }
    for r in rows:
        assert set(r.keys()) == expected_keys
        # rsi_thresholds is JSON-encoded as a list, not a tuple.
        assert isinstance(r["rsi_thresholds"], list)


def test_build_param_grid_no_duplicates() -> None:
    rows = build_param_grid()
    seen = {json.dumps(r, sort_keys=True) for r in rows}
    assert len(seen) == len(rows)


def test_build_param_grid_baseline_present() -> None:
    rows = build_param_grid()
    # Convert the rsi_thresholds tuple in baseline to list for comparison.
    expected = dict(_baseline_combo())
    expected["rsi_thresholds"] = list(expected["rsi_thresholds"])
    assert any(r == expected for r in rows)


def test_viability_kills_adx_above_cap() -> None:
    combo = _baseline_combo()
    combo["adx_max"] = 30.0
    assert not _is_combo_viable(combo)


def test_viability_kills_long_premium_thin_delta_short_dte() -> None:
    combo = _baseline_combo()
    combo["delta"] = 0.40
    combo["dte"] = 14
    assert not _is_combo_viable(combo)


def test_viability_allows_long_premium_thin_delta_long_dte() -> None:
    combo = _baseline_combo()
    combo["delta"] = 0.40
    combo["dte"] = 30
    combo["exit_rule"] = "vwap_snapback"  # 30 DTE excluded for time_stop_5d
    assert _is_combo_viable(combo)


def test_viability_kills_spread_thick_delta_short_dte() -> None:
    combo = _baseline_combo()
    combo["strategy"] = "put_debit_spread_5w"
    combo["iv_rank_band"] = "high"
    combo["delta"] = 0.50
    combo["dte"] = 14
    assert not _is_combo_viable(combo)


def test_viability_kills_rsi2_with_loose_threshold() -> None:
    combo = _baseline_combo()
    combo["rsi_period"] = 2
    combo["rsi_thresholds"] = (30.0, 70.0)
    assert not _is_combo_viable(combo)


def test_viability_kills_rsi14_with_tight_threshold() -> None:
    combo = _baseline_combo()
    combo["rsi_period"] = 14
    combo["rsi_thresholds"] = (25.0, 75.0)
    assert not _is_combo_viable(combo)


def test_viability_kills_z_window_threshold_mismatch_short() -> None:
    combo = _baseline_combo()
    combo["z_window"] = 20
    combo["z_threshold"] = 2.5
    assert not _is_combo_viable(combo)


def test_viability_kills_z_window_threshold_mismatch_long() -> None:
    combo = _baseline_combo()
    combo["z_window"] = 50
    combo["z_threshold"] = 2.0
    combo["exit_rule"] = "time_stop_5d"  # vwap_snapback requires z_window=20
    assert not _is_combo_viable(combo)


def test_viability_kills_high_ivr_outright_long() -> None:
    combo = _baseline_combo()
    combo["iv_rank_band"] = "high"
    combo["strategy"] = "long_put"
    assert not _is_combo_viable(combo)


def test_viability_kills_low_ivr_spread() -> None:
    combo = _baseline_combo()
    combo["strategy"] = "put_debit_spread_5w"
    combo["iv_rank_band"] = "low"
    assert not _is_combo_viable(combo)


def test_viability_kills_vwap_snapback_long_window() -> None:
    combo = _baseline_combo()
    combo["z_window"] = 50
    combo["z_threshold"] = 2.5
    combo["exit_rule"] = "vwap_snapback"
    assert not _is_combo_viable(combo)


def test_viability_kills_time_stop_long_dte() -> None:
    combo = _baseline_combo()
    combo["dte"] = 30
    combo["exit_rule"] = "time_stop_5d"
    assert not _is_combo_viable(combo)


def test_viability_kills_profit_50pct_outright() -> None:
    combo = _baseline_combo()
    combo["strategy"] = "long_call"
    combo["exit_rule"] = "profit_50pct"
    assert not _is_combo_viable(combo)


def test_viability_allows_baseline_long_put() -> None:
    assert _is_combo_viable(_baseline_combo())


def test_viability_allows_canonical_spread() -> None:
    combo = _baseline_combo()
    combo["strategy"] = "call_debit_spread_5w"
    combo["iv_rank_band"] = "high"
    combo["dte"] = 30
    combo["delta"] = 0.50
    combo["exit_rule"] = "profit_50pct"
    assert _is_combo_viable(combo)


def test_viability_allows_rsi2_tight_threshold() -> None:
    combo = _baseline_combo()
    combo["rsi_period"] = 2
    combo["rsi_thresholds"] = (25.0, 75.0)
    assert _is_combo_viable(combo)


# ---------------------------------------------------------------------------
# build_universe
# ---------------------------------------------------------------------------


def test_build_universe_default_static_list_size() -> None:
    universe = build_universe()
    assert len(universe) == DEFAULT_UNIVERSE_SIZE
    # The static list is ordered by inverted ADX rank — top entry is range-bound.
    assert universe[0] == "KO"


def test_build_universe_respects_size_argument() -> None:
    universe = build_universe(size=10)
    assert len(universe) == 10


def test_build_universe_filters_by_adx_cap() -> None:
    # 35 names with ADX in [5, 24.5) — all under the 25 cap.
    feed = [RangeBoundRow(symbol=f"SYM{i:02d}", adx_value=5.0 + i * 0.5) for i in range(35)]
    # Two trending names that must be filtered out.
    feed.append(RangeBoundRow(symbol="TREND1", adx_value=30.0))
    feed.append(RangeBoundRow(symbol="TREND2", adx_value=40.0))
    out = build_universe(size=DEFAULT_UNIVERSE_SIZE, adx_lookup=feed)
    assert "TREND1" not in out
    assert "TREND2" not in out
    # Lowest-ADX entries must come first (sorted ascending).
    assert out[0] == "SYM00"
    assert out[-1] == "SYM29"


def test_build_universe_excludes_non_optionable_and_corp_actions() -> None:
    feed = [RangeBoundRow(symbol=f"SYM{i}", adx_value=10.0) for i in range(28)]
    feed.append(RangeBoundRow(symbol="NOOPT", adx_value=8.0, optionable=False))
    feed.append(RangeBoundRow(symbol="MA1", adx_value=8.0, has_corp_action_in_window=True))
    out = build_universe(size=28, adx_lookup=feed)
    assert "NOOPT" not in out
    assert "MA1" not in out
    assert len(out) == 28


def test_build_universe_raises_when_collapsed() -> None:
    feed = [RangeBoundRow(symbol=f"SYM{i}", adx_value=10.0) for i in range(MIN_UNIVERSE_SIZE - 1)]
    with pytest.raises(ValueError, match="universe collapsed"):
        build_universe(adx_lookup=feed)


# ---------------------------------------------------------------------------
# Thresholds carve-out
# ---------------------------------------------------------------------------


def test_sleeve_mr_thresholds_match_locked_constants() -> None:
    th = sleeve_mr_thresholds()
    assert th.max_dd_ceiling == SLEEVE_MR_MAX_DD_CEILING
    assert th.hit_rate_floor == SLEEVE_MR_HIT_RATE_FLOOR
    assert th.profit_factor_floor == SLEEVE_MR_PROFIT_FACTOR_FLOOR
    assert th.sharpe_floor == SLEEVE_MR_SHARPE_FLOOR
    assert th.min_trades == SLEEVE_MR_MIN_TRADES


# ---------------------------------------------------------------------------
# LongPremiumEV / compute_long_premium_ev
# ---------------------------------------------------------------------------


def test_long_premium_ev_positive_branch() -> None:
    ev = LongPremiumEV(raw_pnl=100.0, expected_max_loss=50.0, win_probability=0.6)
    expected_haircut = 100.0 * (18.0 + 8.0) / 10_000.0
    expected = (100.0 - expected_haircut) * 0.6 - 50.0 * 0.4
    assert ev.expected_value() == pytest.approx(expected)


def test_compute_long_premium_ev_round_trip() -> None:
    ev = compute_long_premium_ev(
        raw_pnl=200.0,
        expected_max_loss=100.0,
        win_probability=0.55,
        notional_at_risk=80.0,
        bankroll=6000.0,
    )
    assert ev.raw_pnl == 200.0
    assert ev.expected_max_loss == 100.0
    assert ev.win_probability == 0.55
    assert ev.expected_value() < 200.0  # haircut applied


def test_compute_long_premium_ev_rejects_zero_bankroll() -> None:
    with pytest.raises(ValueError, match="bankroll must be positive"):
        compute_long_premium_ev(
            raw_pnl=10.0,
            expected_max_loss=5.0,
            win_probability=0.6,
            notional_at_risk=10.0,
            bankroll=0.0,
        )


def test_compute_long_premium_ev_rejects_oversize_notional() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        compute_long_premium_ev(
            raw_pnl=10.0,
            expected_max_loss=5.0,
            win_probability=0.6,
            notional_at_risk=200.0,
            bankroll=6000.0,
        )


def test_compute_long_premium_ev_rejects_invalid_win_probability_low() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_long_premium_ev(
            raw_pnl=10.0,
            expected_max_loss=5.0,
            win_probability=-0.1,
            notional_at_risk=10.0,
            bankroll=6000.0,
        )


def test_compute_long_premium_ev_rejects_invalid_win_probability_high() -> None:
    with pytest.raises(ValueError, match="win_probability"):
        compute_long_premium_ev(
            raw_pnl=10.0,
            expected_max_loss=5.0,
            win_probability=1.1,
            notional_at_risk=10.0,
            bankroll=6000.0,
        )


# ---------------------------------------------------------------------------
# PromotionDecision dataclass
# ---------------------------------------------------------------------------


def test_promotion_decision_to_dict_minimal() -> None:
    decision = PromotionDecision(
        passed=False,
        n_param_rows=0,
        n_param_rows_passed=0,
        best_row=None,
        best_gate_result=None,
        failing_summary={},
    )
    out = decision.to_dict()
    assert out == {
        "passed": False,
        "n_param_rows": 0,
        "n_param_rows_passed": 0,
        "failing_summary": {},
    }


def test_promotion_decision_to_dict_with_best_row() -> None:
    decision = PromotionDecision(
        passed=False,
        n_param_rows=1,
        n_param_rows_passed=0,
        best_row={"strategy": "long_put"},
        best_gate_result=None,
        failing_summary={"sharpe": 1},
    )
    out = decision.to_dict()
    assert out["best_row"] == {"strategy": "long_put"}
    assert out["failing_summary"] == {"sharpe": 1}


def test_promotion_decision_to_dict_with_gate_result() -> None:
    from optionsr_compute.eight_gate import GateOutcome, GateResult

    gr = GateResult(
        passed=True,
        outcomes=(GateOutcome(gate="sharpe", passed=True, observed=1.5, threshold=1.0),),
        thresholds=GateThresholds(),
        summary={"sharpe": 1.5},
    )
    decision = PromotionDecision(
        passed=True,
        n_param_rows=1,
        n_param_rows_passed=1,
        best_row={"strategy": "long_put"},
        best_gate_result=gr,
        failing_summary={},
    )
    out = decision.to_dict()
    assert out["best_gate_result"]["passed"] is True


# ---------------------------------------------------------------------------
# _aggregate_returns_for_row / _fold_returns
# ---------------------------------------------------------------------------


def _build_sweep_df(rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame.from_records(rows)


def test_aggregate_returns_empty_when_no_match() -> None:
    df = _build_sweep_df([{"params": "k1", "fold_start": "2024-01-01", "pnl": 1.0}])
    out = _aggregate_returns_for_row(df, "missing")
    assert out.empty


def test_aggregate_returns_returns_pnl_series() -> None:
    df = _build_sweep_df(
        [
            {"params": "k1", "fold_start": "2024-01-01", "pnl": 1.0},
            {"params": "k1", "fold_start": "2024-04-01", "pnl": -0.5},
            {"params": "k2", "fold_start": "2024-01-01", "pnl": 99.0},
        ]
    )
    out = _aggregate_returns_for_row(df, "k1")
    assert list(out) == [1.0, -0.5]


def test_fold_returns_empty_when_no_match() -> None:
    df = _build_sweep_df([{"params": "k1", "fold_start": "2024-01-01", "pnl": 1.0}])
    assert _fold_returns(df, "missing") == []


def test_fold_returns_groups_by_fold_start() -> None:
    df = _build_sweep_df(
        [
            {"params": "k1", "fold_start": "2024-01-01", "pnl": 0.5},
            {"params": "k1", "fold_start": "2024-01-01", "pnl": 0.5},
            {"params": "k1", "fold_start": "2024-04-01", "pnl": -0.2},
        ]
    )
    folds = _fold_returns(df, "k1")
    assert sorted(folds) == [-0.2, 1.0]


# ---------------------------------------------------------------------------
# check_promotion
# ---------------------------------------------------------------------------


def test_check_promotion_empty_dataframe_fail_closed() -> None:
    decision = check_promotion(pd.DataFrame())
    assert decision.passed is False
    assert decision.n_param_rows == 0
    assert decision.best_row is None


def test_check_promotion_missing_params_column_fail_closed() -> None:
    decision = check_promotion(pd.DataFrame({"pnl": [1.0]}))
    assert decision.passed is False


def test_check_promotion_synthetic_fails_all_gates() -> None:
    # Synthetic returns wide enough to register but Sharpe far below 1.0 +
    # no perturbation / regime data → guaranteed fail-closed.
    rows: list[dict[str, object]] = []
    for i in range(20):
        rows.append(
            {
                "params": json.dumps({"strategy": "long_put", "i": 0}, sort_keys=True),
                "fold_start": f"2024-0{(i % 5) + 1}-01",
                "pnl": 0.001 * (1 if i % 2 == 0 else -1),
                "sleeve": "MR",
            }
        )
    df = _build_sweep_df(rows)
    decision = check_promotion(df)
    assert decision.passed is False
    assert decision.n_param_rows == 1
    assert decision.n_param_rows_passed == 0
    assert decision.best_row is not None


def test_check_promotion_non_json_params_falls_back_to_string() -> None:
    df = _build_sweep_df(
        [
            {"params": "not-json", "fold_start": "2024-01-01", "pnl": 0.1},
            {"params": "not-json", "fold_start": "2024-04-01", "pnl": 0.1},
        ]
    )
    decision = check_promotion(df)
    assert decision.best_row == {"params": "not-json"}


def test_check_promotion_passes_with_loose_thresholds_and_inputs() -> None:
    # Force a pass by (a) loosening thresholds, (b) supplying perturbation
    # and regime inputs so gates 6 and 8 can pass, (c) constructing a
    # returns series with high mean / low std + positive folds.
    rng_returns = [0.005] * 200
    params_key = json.dumps({"strategy": "long_put"}, sort_keys=True)
    rows = [
        {
            "params": params_key,
            "fold_start": f"2024-0{(i % 5) + 1}-01",
            "pnl": rng_returns[i],
            "sleeve": "MR",
        }
        for i in range(200)
    ]
    df = _build_sweep_df(rows)
    loose = GateThresholds(
        hit_rate_floor=0.5,
        profit_factor_floor=1.0,
        sharpe_floor=0.0,
        max_dd_ceiling=1.0,
        min_trades=10,
        param_robustness_k=1,
        param_robustness_n=1,
    )
    perts = {params_key: [0.01]}
    regimes = {params_key: {"chop": 1.0}}
    decision = check_promotion(
        df,
        thresholds=loose,
        perturbation_returns_by_row=perts,
        regime_sharpes_by_row=regimes,
    )
    assert decision.passed is True
    assert decision.n_param_rows_passed == 1
    assert decision.best_gate_result is not None
    assert decision.best_gate_result.passed is True


def test_check_promotion_records_failing_gate_summary() -> None:
    params_key = json.dumps({"strategy": "long_call"}, sort_keys=True)
    rows = [
        {
            "params": params_key,
            "fold_start": "2024-01-01",
            "pnl": -0.05,
            "sleeve": "MR",
        }
        for _ in range(20)
    ]
    df = _build_sweep_df(rows)
    decision = check_promotion(df)
    # Synthetic loss-only data must trigger at least the hit_rate, profit_factor
    # and sharpe gates; record their counts in the failing_summary.
    assert decision.failing_summary
    assert any(
        gate in decision.failing_summary for gate in ("hit_rate", "profit_factor", "sharpe")
    )


def test_check_promotion_breaks_tie_by_sharpe() -> None:
    # Two rows with the same number of failing gates but row B has higher
    # mean return → higher Sharpe → should win the tie-break (line 459 branch).
    rows: list[dict[str, object]] = []
    pa = json.dumps({"strategy": "long_put"}, sort_keys=True)
    pb = json.dumps({"strategy": "long_call"}, sort_keys=True)
    for i in range(60):
        rows.append(
            {"params": pa, "fold_start": f"2024-0{(i % 5) + 1}-01", "pnl": 0.001, "sleeve": "MR"}
        )
    for i in range(60):
        rows.append(
            {"params": pb, "fold_start": f"2024-0{(i % 5) + 1}-01", "pnl": 0.003, "sleeve": "MR"}
        )
    df = _build_sweep_df(rows)
    decision = check_promotion(df)
    # Both fail (sample-size, sharpe, etc.) — tie-break must pick higher mean.
    assert decision.best_row is not None
    assert decision.best_row.get("strategy") == "long_call"


def test_check_promotion_picks_best_row_by_fewest_failing_gates() -> None:
    # Two param rows: row A has more positive returns than row B. Even if
    # neither passes, the decision's best_gate_result must come from row A
    # (fewer failing gates).
    rows: list[dict[str, object]] = []
    pa = json.dumps({"strategy": "long_put"}, sort_keys=True)
    pb = json.dumps({"strategy": "long_call"}, sort_keys=True)
    for i in range(60):
        rows.append(
            {"params": pa, "fold_start": f"2024-0{(i % 5) + 1}-01", "pnl": 0.005, "sleeve": "MR"}
        )
    for i in range(60):
        rows.append(
            {"params": pb, "fold_start": f"2024-0{(i % 5) + 1}-01", "pnl": -0.01, "sleeve": "MR"}
        )
    df = _build_sweep_df(rows)
    decision = check_promotion(df)
    assert decision.best_row is not None
    # row A wins because its hit-rate / sharpe summary outscores B's.
    assert decision.best_row.get("strategy") == "long_put"
