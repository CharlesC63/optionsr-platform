"""Unit tests for :mod:`risk.pre_trade_checks`.

Exercises every gate, every book-cap, and every operational check.
"""

from __future__ import annotations

import datetime
import json

import pytest
from risk.policies import RejectionReason, RiskSettings
from risk.portfolio_state import PortfolioState
from risk.pre_trade_checks import (
    check_buying_power,
    check_circuit_breakers,
    check_correlation,
    check_execution_context,
    check_max_gross_delta,
    check_max_net_delta,
    check_max_vega,
    check_per_day_risk_cap,
    check_per_name_cap,
    check_per_sleeve_cap,
    check_regime_band,
    check_sleeve_status,
    gate_1_ema_stack,
    gate_2_ensemble_score,
    gate_3_tenor,
    gate_4_ev,
    gate_5_p_win_haircut,
    gate_6_spread,
    run_book_caps,
    run_six_gates,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Six pre-trade EV gates
# ---------------------------------------------------------------------------


class TestGate1EMA:
    def test_pass_when_aligned(self) -> None:
        assert gate_1_ema_stack({"ema_stack_aligned": True}).ok

    def test_pass_when_missing_field(self) -> None:
        assert gate_1_ema_stack({}).ok

    def test_fail_when_not_aligned(self) -> None:
        result = gate_1_ema_stack({"ema_stack_aligned": False})
        assert not result.ok
        assert result.reason == RejectionReason.GATE_1_EMA_STACK


class TestGate2Ensemble:
    def test_pass(self, risk_settings: RiskSettings) -> None:
        assert gate_2_ensemble_score({"ensemble_score": "12.0"}, risk_settings).ok

    def test_fail_below_min(self, risk_settings: RiskSettings) -> None:
        result = gate_2_ensemble_score({"ensemble_score": "5.0"}, risk_settings)
        assert not result.ok
        assert result.reason == RejectionReason.GATE_2_ENSEMBLE_SCORE
        assert result.gate_value == "5.0000"


class TestGate3Tenor:
    def test_pass(self) -> None:
        assert gate_3_tenor({"tenor_matched": True}).ok

    def test_fail(self) -> None:
        assert gate_3_tenor({"tenor_matched": False}).reason == RejectionReason.GATE_3_TENOR


class TestGate4EV:
    def test_pass(self, risk_settings: RiskSettings) -> None:
        assert gate_4_ev({"expected_ev_per_dollar": "0.10"}, risk_settings).ok

    def test_fail(self, risk_settings: RiskSettings) -> None:
        result = gate_4_ev({"expected_ev_per_dollar": "0.01"}, risk_settings)
        assert result.reason == RejectionReason.GATE_4_EV


class TestGate5HairCut:
    def test_pass_with_explicit_haircut(self, risk_settings: RiskSettings) -> None:
        assert gate_5_p_win_haircut(
            {"p_win_base": "0.60", "p_win_haircut": "0.55"}, risk_settings
        ).ok

    def test_fail_when_haircut_zero(self, risk_settings: RiskSettings) -> None:
        result = gate_5_p_win_haircut({"p_win_base": "0.04", "p_win_haircut": "0.0"}, risk_settings)
        assert result.reason == RejectionReason.GATE_5_P_WIN_HAIRCUT

    def test_derived_when_not_provided(self, risk_settings: RiskSettings) -> None:
        # 0.60 - 0.05 = 0.55 → pass
        result = gate_5_p_win_haircut({"p_win_base": "0.60"}, risk_settings)
        assert result.ok


class TestGate6Spread:
    def test_skipped_when_field_missing(self, risk_settings: RiskSettings) -> None:
        assert gate_6_spread({}, risk_settings).ok

    def test_pass(self, risk_settings: RiskSettings) -> None:
        assert gate_6_spread({"current_spread_pct": "0.05"}, risk_settings).ok

    def test_fail(self, risk_settings: RiskSettings) -> None:
        result = gate_6_spread({"current_spread_pct": "0.30"}, risk_settings)
        assert result.reason == RejectionReason.GATE_6_SPREAD


def test_run_six_gates_passes_clean_candidate(
    risk_settings: RiskSettings, passing_candidate: dict
) -> None:
    assert run_six_gates(passing_candidate, risk_settings).ok


def test_run_six_gates_first_failure_wins(risk_settings: RiskSettings, candidate_factory) -> None:
    cand = candidate_factory(ema_stack_aligned=False, expected_ev_per_dollar="0.001")
    result = run_six_gates(cand, risk_settings)
    assert result.reason == RejectionReason.GATE_1_EMA_STACK


# ---------------------------------------------------------------------------
# Book-level caps
# ---------------------------------------------------------------------------


@pytest.fixture()
def empty_snapshot() -> object:
    """Build an empty 100k-AUM portfolio snapshot."""
    p = PortfolioState(aum=100_000.0)
    return p.snapshot()


def test_check_buying_power_fail_zero_total() -> None:
    p = PortfolioState(aum=100_000.0, total_buying_power=0.0)
    settings = RiskSettings()
    result = check_buying_power(100.0, p.snapshot(), settings)
    assert not result.ok


def test_check_buying_power_pass(empty_snapshot, risk_settings: RiskSettings) -> None:
    assert check_buying_power(100.0, empty_snapshot, risk_settings).ok


def test_check_buying_power_fail_over_remaining(risk_settings: RiskSettings) -> None:
    p = PortfolioState(aum=100_000.0, total_buying_power=100.0)
    result = check_buying_power(500.0, p.snapshot(), risk_settings)
    assert not result.ok


def test_check_buying_power_fail_over_utilisation(risk_settings: RiskSettings) -> None:
    settings = risk_settings.model_copy(update={"bp_utilization_max": 0.10})
    p = PortfolioState(aum=100_000.0)
    result = check_buying_power(50_000.0, p.snapshot(), settings)
    assert not result.ok


def test_check_per_name_cap_pass(empty_snapshot, risk_settings: RiskSettings) -> None:
    assert check_per_name_cap("AAPL", 1_000.0, empty_snapshot, risk_settings).ok


def test_check_per_name_cap_fail(risk_settings: RiskSettings) -> None:
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="AAPL",
        contracts=10,
        cost_basis=4_500.0,
    )
    result = check_per_name_cap("AAPL", 1_000.0, p.snapshot(), risk_settings)
    assert result.reason == RejectionReason.PER_NAME_CAP


def test_check_per_name_cap_spx_pair(risk_settings: RiskSettings) -> None:
    """SPX position counts as 10x SPY."""
    p = PortfolioState(aum=100_000.0)
    # 500 dollars of SPX = 5,000 dollars SPY-equivalent — fills name cap (5%)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="SPX",
        contracts=1,
        cost_basis=500.0,
    )
    result = check_per_name_cap("SPY", 100.0, p.snapshot(), risk_settings)
    assert not result.ok
    assert result.reason == RejectionReason.SPX_SPY_PAIR


def test_check_per_sleeve_cap_pass(empty_snapshot, risk_settings: RiskSettings) -> None:
    assert check_per_sleeve_cap("A", 1000.0, empty_snapshot, risk_settings).ok


def test_check_per_sleeve_cap_fail(risk_settings: RiskSettings) -> None:
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t",
        signal_id="s",
        sleeve_id="A",
        underlying="X",
        contracts=1,
        cost_basis=24_000.0,
    )
    result = check_per_sleeve_cap("A", 5_000.0, p.snapshot(), risk_settings)
    assert result.reason == RejectionReason.PER_SLEEVE_CAP


def test_check_per_day_risk_cap_pass(empty_snapshot, risk_settings: RiskSettings) -> None:
    assert check_per_day_risk_cap(1_000.0, empty_snapshot, risk_settings).ok


def test_check_per_day_risk_cap_fail(risk_settings: RiskSettings) -> None:
    settings = risk_settings.model_copy(update={"per_day_risk_cap_pct": 0.02})
    p = PortfolioState(aum=100_000.0)
    p.reserve_pending(
        trade_id="t",
        signal_id="s",
        sleeve_id="A",
        underlying="X",
        contracts=1,
        cost_basis=1_900.0,
    )
    result = check_per_day_risk_cap(200.0, p.snapshot(), settings)
    assert result.reason == RejectionReason.PER_DAY_RISK_CAP


def test_check_max_gross_delta_pass(empty_snapshot, risk_settings: RiskSettings) -> None:
    assert check_max_gross_delta(100.0, empty_snapshot, risk_settings).ok


def test_check_max_gross_delta_fail(empty_snapshot, risk_settings: RiskSettings) -> None:
    # 50% of 100k AUM = 50k cap; proposed 51k breaches
    result = check_max_gross_delta(60_000.0, empty_snapshot, risk_settings)
    assert result.reason == RejectionReason.MAX_GROSS_DELTA


def test_check_max_net_delta_fail(empty_snapshot, risk_settings: RiskSettings) -> None:
    result = check_max_net_delta(30_000.0, empty_snapshot, risk_settings)
    assert result.reason == RejectionReason.MAX_NET_DELTA


def test_check_max_vega_fail(empty_snapshot, risk_settings: RiskSettings) -> None:
    # 1% of 100k AUM = 1000 cap
    result = check_max_vega(2_000.0, empty_snapshot, risk_settings)
    assert result.reason == RejectionReason.MAX_VEGA


def test_check_correlation_pass_low_rho(empty_snapshot, risk_settings: RiskSettings) -> None:
    correlations = {"QQQ": {"SPY": 0.3}}
    assert check_correlation("QQQ", 100.0, correlations, empty_snapshot, risk_settings).ok


def test_check_correlation_fail(risk_settings: RiskSettings) -> None:
    p = PortfolioState(aum=100_000.0)
    # 80% of 5k name cap = 4000 — > half_cap (2500) so triggers fail when combined > cap
    p.reserve_pending(
        trade_id="t",
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        contracts=1,
        cost_basis=4_000.0,
    )
    correlations = {"QQQ": {"SPY": 0.95}}
    result = check_correlation("QQQ", 2_000.0, correlations, p.snapshot(), risk_settings)
    assert result.reason == RejectionReason.CORRELATION_LIMIT


def test_run_book_caps_passes(empty_snapshot, risk_settings: RiskSettings) -> None:
    result = run_book_caps(
        underlying="SPY",
        sleeve_id="A",
        proposed_dollars=500.0,
        proposed_delta=10.0,
        proposed_vega=50.0,
        snapshot=empty_snapshot,
        settings=risk_settings,
    )
    assert result.ok


def test_run_book_caps_fails_first(empty_snapshot, risk_settings: RiskSettings) -> None:
    result = run_book_caps(
        underlying="SPY",
        sleeve_id="A",
        proposed_dollars=10_000.0,  # exceeds 5% per-name cap (5000)
        proposed_delta=10.0,
        proposed_vega=50.0,
        snapshot=empty_snapshot,
        settings=risk_settings,
    )
    assert not result.ok
    # SPY is treated as part of the SPX/SPY pair, so the rejection reason
    # comes back as SPX_SPY_PAIR (still a per-name-cap bucket downstream).
    assert result.reason in (RejectionReason.PER_NAME_CAP, RejectionReason.SPX_SPY_PAIR)


# ---------------------------------------------------------------------------
# Operational gates
# ---------------------------------------------------------------------------


def test_check_circuit_breakers_no_breakers() -> None:
    assert check_circuit_breakers({}).ok


def test_check_circuit_breakers_blocking() -> None:
    payload = {"scope": "global", "status": "open", "action": "halt"}
    result = check_circuit_breakers({"global": json.dumps(payload)})
    assert not result.ok
    assert result.reason == RejectionReason.CIRCUIT_BREAKER_TRIPPED


def test_check_circuit_breakers_non_blocking() -> None:
    payload = {"scope": "monitor", "status": "open", "action": "halt"}
    # monitor is not in the blocking_scopes set
    assert check_circuit_breakers({"monitor": json.dumps(payload)}).ok


def test_check_circuit_breakers_invalid_json_skipped() -> None:
    assert check_circuit_breakers({"global": "not-json"}).ok


def test_check_execution_context_none_passes(risk_settings: RiskSettings) -> None:
    assert check_execution_context(None, risk_settings).ok


def test_check_execution_context_stressed(risk_settings: RiskSettings) -> None:
    ctx = {"is_stressed_intraday": True, "stress_reason": "nbbo_outage"}
    result = check_execution_context(ctx, risk_settings)
    assert result.reason == RejectionReason.CONTEXT_STRESSED


def test_check_execution_context_stale(risk_settings: RiskSettings) -> None:
    settings = risk_settings.model_copy(update={"execution_context_max_age_s": 30})
    now = datetime.datetime.now(tz=UTC)
    bar_close = now - datetime.timedelta(seconds=120)
    ctx = {"bar_close_ts": bar_close.isoformat()}
    result = check_execution_context(ctx, settings, now_utc=now)
    assert result.reason == RejectionReason.CONTEXT_STALE


def test_check_execution_context_fresh(risk_settings: RiskSettings) -> None:
    now = datetime.datetime.now(tz=UTC)
    ctx = {"bar_close_ts": now.isoformat()}
    assert check_execution_context(ctx, risk_settings, now_utc=now).ok


def test_check_execution_context_unparseable_passes(risk_settings: RiskSettings) -> None:
    ctx = {"bar_close_ts": "not-a-timestamp"}
    assert check_execution_context(ctx, risk_settings).ok


def test_check_execution_context_no_bar_close_passes(risk_settings: RiskSettings) -> None:
    assert check_execution_context({}, risk_settings).ok


def test_check_sleeve_status_active() -> None:
    result = check_sleeve_status("A", {"A": "active"}, "sig", set(), set())
    assert result.ok


def test_check_sleeve_status_paused() -> None:
    result = check_sleeve_status("A", {"A": "paused"}, "sig", set(), set())
    assert result.reason == RejectionReason.SLEEVE_PAUSED


def test_check_sleeve_status_signal_paused() -> None:
    result = check_sleeve_status("A", {"A": "active"}, "sig", {"sig"}, set())
    assert result.reason == RejectionReason.SLEEVE_PAUSED


def test_check_sleeve_status_signal_retired() -> None:
    result = check_sleeve_status("A", {"A": "active"}, "sig", set(), {"sig"})
    assert result.reason == RejectionReason.SLEEVE_RETIRED


def test_check_regime_band_skip_when_missing() -> None:
    assert check_regime_band(None, None).ok


def test_check_regime_band_pass_aligned() -> None:
    cand = {"trend": "up", "state_hmm": 1}
    cur = {"trend": "up", "state_hmm": 1}
    assert check_regime_band(cand, cur).ok


def test_check_regime_band_fail_trend() -> None:
    cand = {"trend": "up"}
    cur = {"trend": "down"}
    result = check_regime_band(cand, cur)
    assert result.reason == RejectionReason.OUTSIDE_REGIME_BAND


def test_check_regime_band_fail_hmm() -> None:
    cand = {"state_hmm": 1}
    cur = {"state_hmm": 2}
    result = check_regime_band(cand, cur)
    assert result.reason == RejectionReason.OUTSIDE_REGIME_BAND


# ---------------------------------------------------------------------------
# RejectionReason → schema mapping
# ---------------------------------------------------------------------------


def test_every_rejection_reason_maps_to_schema_enum() -> None:
    valid_schema_enum = {
        "gate_1_ema_stack",
        "gate_2_ensemble_score",
        "gate_3_tenor",
        "gate_4_ev",
        "gate_5_p_win_haircut",
        "gate_6_spread",
        "book_per_name_cap",
        "book_per_sleeve_cap",
        "book_per_day_risk_cap",
        "book_vega_cap",
        "circuit_breaker",
        "context_stale",
        "context_stressed",
        "regime_mismatch",
    }
    for reason in RejectionReason:
        mapped = reason.to_schema_value()
        assert mapped in valid_schema_enum, f"{reason} → {mapped} not in schema enum"


# ---------------------------------------------------------------------------
# Coverage completion — pre_trade_checks.py gaps
# ---------------------------------------------------------------------------


def test_to_float_int_input_returns_float() -> None:
    """``_to_float(7)`` must return ``7.0`` — covers line 75."""
    from risk.pre_trade_checks import _to_float

    assert _to_float(7) == 7.0
    assert _to_float(7.5) == 7.5


def test_to_float_unparseable_returns_default() -> None:
    """Bad input falls back to default — covers lines 78-79."""
    from risk.pre_trade_checks import _to_float

    assert _to_float("not-a-number") == 0.0
    assert _to_float("garbage", default=42.0) == 42.0


def test_check_per_name_cap_spxw_underlying_scales_proposed(
    risk_settings: RiskSettings,
) -> None:
    """When the candidate IS an SPX-pair underlying, ``proposed_dollars`` is
    scaled by ``spx_spy_pair_factor`` — covers line 297."""
    p = PortfolioState(aum=100_000.0)
    # 1$ of SPXW → 10$ SPY-equivalent. With cap=5% (5000$), 600$ SPXW (=6000$) trips.
    result = check_per_name_cap("SPXW", 600.0, p.snapshot(), risk_settings)
    assert not result.ok
    assert result.reason == RejectionReason.SPX_SPY_PAIR


def test_check_correlation_below_half_cap_passes(
    risk_settings: RiskSettings,
) -> None:
    """If the correlated other-name's exposure is below half the cap, the
    correlation check still passes even with a high rho — covers branch 444->440."""
    p = PortfolioState(aum=100_000.0)
    # Tiny existing exposure: 100$ of QQQ vs cap of 5000$ — well below half_cap.
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="QQQ",
        contracts=1,
        cost_basis=100.0,
    )
    correlations = {"AAPL": {"QQQ": 0.99}}
    # Even a huge proposed_dollars cannot fail because other_used (100) < half_cap (2500).
    result = check_correlation("AAPL", 50_000.0, correlations, p.snapshot(), risk_settings)
    assert result.ok


def test_run_book_caps_with_overrides(
    empty_snapshot, risk_settings: RiskSettings
) -> None:
    """F-F-01: when global caps are passed, the function builds an effective
    settings shim — covers lines 505-510."""
    result = run_book_caps(
        underlying="AAPL",
        sleeve_id="A",
        proposed_dollars=100.0,
        proposed_delta=0.5,
        proposed_vega=0.02,
        snapshot=empty_snapshot,
        settings=risk_settings,
        global_per_name_cap_pct=0.10,
        global_per_day_risk_cap_pct=0.05,
    )
    assert result.ok


def test_check_buying_power_proposed_over_remaining_separate_path(
    risk_settings: RiskSettings,
) -> None:
    """When utilisation is OK but ``proposed_dollars`` exceeds bp_remaining,
    the check fails on the ``proposed > remaining`` guard — covers line 257."""
    p = PortfolioState(aum=100_000.0, total_buying_power=1000.0)
    p.reserve_pending(
        trade_id="t1",
        signal_id="s",
        sleeve_id="A",
        underlying="AAPL",
        contracts=1,
        cost_basis=900.0,  # bp_used=900, bp_remaining=100
    )
    # utilisation = (900 + 50) / 1000 = 0.95 ≤ 0.95 max, but proposed 50 < remaining 100 fails the second check.
    # Actually need proposed > remaining 100. Use proposed=110.
    # new_used = 900 + 110 = 1010 > 1000 total → utilisation = 1.01 > 0.95 → fails first.
    # So we need util_max low enough to skip first guard. Use settings with util_max=1.0
    settings = risk_settings.model_copy(update={"bp_utilization_max": 1.0})
    result = check_buying_power(110.0, p.snapshot(), settings)
    assert not result.ok
    assert result.reason == RejectionReason.BP_INSUFFICIENT


def test_run_book_caps_only_per_name_override(
    empty_snapshot, risk_settings: RiskSettings
) -> None:
    """Only ``global_per_name_cap_pct`` override — covers branch 506->508."""
    result = run_book_caps(
        underlying="AAPL",
        sleeve_id="A",
        proposed_dollars=100.0,
        proposed_delta=0.5,
        proposed_vega=0.02,
        snapshot=empty_snapshot,
        settings=risk_settings,
        global_per_name_cap_pct=0.08,
    )
    assert result.ok


def test_run_book_caps_only_per_day_override(
    empty_snapshot, risk_settings: RiskSettings
) -> None:
    """Only ``global_per_day_risk_cap_pct`` override — covers branch 508->510."""
    result = run_book_caps(
        underlying="AAPL",
        sleeve_id="A",
        proposed_dollars=100.0,
        proposed_delta=0.5,
        proposed_vega=0.02,
        snapshot=empty_snapshot,
        settings=risk_settings,
        global_per_day_risk_cap_pct=0.04,
    )
    assert result.ok
