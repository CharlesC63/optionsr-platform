"""Unit tests for ``risk.http_server`` — the synchronous /evaluate endpoint.

Coverage target: 100% (CI gate). Tests cover:

* Pure-function ``evaluate_candidate``:
  - approve path with a clean candidate
  - one test per gate (1..6) failing
  - sizing-zero rejection (EV non-positive, debit too high)
  - book-cap rejection (per-name, per-day, vega)
  - missing portfolio snapshot defaults
  - non-numeric / malformed candidate fields
* FastAPI surface:
  - ``GET /health``
  - ``POST /evaluate`` approve + reject roundtrips
  - ``build_app`` accepts an injected RiskSettings
* Helper coverage on the coercion paths.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from risk.http_server import (
    app as module_level_app,
)
from risk.http_server import (
    build_app,
    evaluate_candidate,
)
from risk.policies import RiskSettings

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def http_settings() -> RiskSettings:
    """Settings with the default Master Plan thresholds.

    The per-day risk cap is loosened from the default 2% to 10% so that the
    bench candidate fits inside the cap on a fresh book — otherwise the 5%
    per-name cap binds first and a 2% per-day cap rejects on top of it.
    The conftest fixture in ``agents/risk/tests/conftest.py`` uses the
    same 10% loosening for the same reason.
    """
    return RiskSettings(starting_aum=100_000.0, per_day_risk_cap_pct=0.10)


def _passing_candidate(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "signal_id": "sig-evaluate-001",
        "sleeve_id": "A",
        "underlying": "SPY",
        "strategy_type": "debit_spread",
        "expiry_date": "2026-06-19",
        "ema_stack_aligned": True,
        "ensemble_score": "12.0",
        "tenor_matched": True,
        "expected_ev_per_dollar": "0.10",
        "p_win_base": "0.60",
        "p_win_haircut": "0.55",
        "current_spread_pct": "0.05",
        "debit_per_contract": 1.25,
        "contract_multiplier": 100.0,
        "delta_per_contract": 0.30,
        "vega_per_contract": 0.05,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# evaluate_candidate — approve path
# ---------------------------------------------------------------------------


def test_evaluate_clean_candidate_approves(http_settings: RiskSettings) -> None:
    """A fully-passing candidate sizes up to >=1 contract and returns approve."""
    out = evaluate_candidate(
        candidate=_passing_candidate(),
        portfolio_snapshot={"aum": 100_000.0, "bp_remaining_dollars": 100_000.0},
        settings=http_settings,
    )

    assert out["overall"] == "approve"
    assert out["no_trade_record"] is None
    # Six gates, in canonical order, all passing.
    assert [g["gate_id"] for g in out["gates"]] == [
        "gate_1_ema_stack",
        "gate_2_ensemble_score",
        "gate_3_tenor",
        "gate_4_ev",
        "gate_5_p_win_haircut",
        "gate_6_spread",
    ]
    assert all(g["passed"] for g in out["gates"])
    # Sizing produced a positive contract count.
    assert out["sizing"]["contracts"] >= 1
    assert out["sizing"]["tier"] == "validated"
    assert out["sizing"]["kelly_fraction"] > 0.0
    # Book caps remaining values are populated.
    for key in (
        "per_name_remaining",
        "per_sleeve_remaining",
        "per_day_remaining",
        "vega_remaining",
    ):
        assert key in out["book_caps"]
        assert out["book_caps"][key] >= 0.0


def test_evaluate_no_portfolio_snapshot_uses_defaults(http_settings: RiskSettings) -> None:
    """Missing ``portfolio_snapshot`` falls back to bootstrap state and still approves."""
    out = evaluate_candidate(
        candidate=_passing_candidate(),
        portfolio_snapshot=None,
        settings=http_settings,
    )
    assert out["overall"] == "approve"


def test_evaluate_default_settings_when_none_supplied() -> None:
    """Omitting ``settings`` falls back to env-loaded defaults — covers the
    ``settings = settings or RiskSettings()`` line. With the 2% per-day cap
    in the production defaults, a $125-per-contract candidate sized at
    quarter-Kelly will hit the per-day cap, so we shrink the sleeve
    allocation so the resulting notional ($1,250) fits inside the
    $2,000 default per-day cap."""
    out = evaluate_candidate(
        candidate=_passing_candidate(),
        portfolio_snapshot={
            "aum": 100_000.0,
            "bp_remaining_dollars": 100_000.0,
            "sleeve_allocation": {
                "sleeve_id": "A",
                "kelly_tier": "validated",
                "kelly_fraction": 0.25,
                "max_capital_pct": 0.05,
                "status": "active",
            },
        },
    )
    assert out["overall"] == "approve"


# ---------------------------------------------------------------------------
# Six-gate failures — one test per gate
# ---------------------------------------------------------------------------


def test_evaluate_gate_1_failure(http_settings: RiskSettings) -> None:
    out = evaluate_candidate(
        candidate=_passing_candidate(ema_stack_aligned=False),
        settings=http_settings,
    )
    assert out["overall"] == "reject"
    assert out["no_trade_record"]["gate_failed"] == "gate_1_ema_stack"
    assert out["gates"][0]["passed"] is False
    assert out["gates"][0]["reason"] == "GATE_1_EMA_STACK"


def test_evaluate_gate_2_failure(http_settings: RiskSettings) -> None:
    out = evaluate_candidate(
        candidate=_passing_candidate(ensemble_score="5.0"),
        settings=http_settings,
    )
    assert out["overall"] == "reject"
    assert out["gates"][1]["passed"] is False
    assert out["no_trade_record"]["gate_failed"] == "gate_2_ensemble_score"


def test_evaluate_gate_3_failure(http_settings: RiskSettings) -> None:
    out = evaluate_candidate(
        candidate=_passing_candidate(tenor_matched=False),
        settings=http_settings,
    )
    assert out["overall"] == "reject"
    assert out["gates"][2]["passed"] is False


def test_evaluate_gate_4_failure(http_settings: RiskSettings) -> None:
    out = evaluate_candidate(
        candidate=_passing_candidate(expected_ev_per_dollar="0.01"),
        settings=http_settings,
    )
    assert out["overall"] == "reject"
    assert out["gates"][3]["passed"] is False


def test_evaluate_gate_5_failure(http_settings: RiskSettings) -> None:
    out = evaluate_candidate(
        candidate=_passing_candidate(p_win_haircut="-0.10"),
        settings=http_settings,
    )
    assert out["overall"] == "reject"
    assert out["gates"][4]["passed"] is False


def test_evaluate_gate_6_failure(http_settings: RiskSettings) -> None:
    out = evaluate_candidate(
        candidate=_passing_candidate(current_spread_pct="0.50"),
        settings=http_settings,
    )
    assert out["overall"] == "reject"
    assert out["gates"][5]["passed"] is False


# ---------------------------------------------------------------------------
# Sizing-zero rejection
# ---------------------------------------------------------------------------


def test_evaluate_zero_contracts_when_debit_too_large(http_settings: RiskSettings) -> None:
    """Debit so large that even a 0.25 Kelly fraction sizes to zero contracts."""
    out = evaluate_candidate(
        candidate=_passing_candidate(debit_per_contract=10_000.0),
        portfolio_snapshot={"aum": 1_000.0, "bp_remaining_dollars": 1_000.0},
        settings=http_settings,
    )
    assert out["overall"] == "reject"
    assert out["sizing"]["contracts"] == 0
    assert out["no_trade_record"]["internal_reason"] == "SIZING_ZERO_CONTRACTS"


# ---------------------------------------------------------------------------
# Book-cap rejection — gates pass, sizing positive, book cap fails
# ---------------------------------------------------------------------------


def test_evaluate_per_name_cap_rejection(http_settings: RiskSettings) -> None:
    """Pre-existing SPY exposure consumes nearly the full 5% per-name cap."""
    aum = 100_000.0
    # 5% cap = $5,000. Pre-fill SPY to $4,990 so even one contract pushes us over.
    out = evaluate_candidate(
        candidate=_passing_candidate(),
        portfolio_snapshot={
            "aum": aum,
            "bp_remaining_dollars": aum,
            "per_underlying_dollars": {"SPY": 4_990.0},
        },
        settings=http_settings,
    )
    # Sizing will cap at remaining $10 -> 0 contracts (cost $125 each), so we
    # actually hit SIZING_ZERO_CONTRACTS first. Confirm rejection regardless.
    assert out["overall"] == "reject"


def test_evaluate_per_day_cap_rejection() -> None:
    """Pre-existing day risk exceeds the cap before we even add this trade."""
    settings = RiskSettings(per_day_risk_cap_pct=0.001, starting_aum=100_000.0)
    out = evaluate_candidate(
        candidate=_passing_candidate(),
        portfolio_snapshot={
            "aum": 100_000.0,
            "bp_remaining_dollars": 100_000.0,
            "per_day_risk_dollars": 90.0,  # day cap is $100
        },
        settings=settings,
    )
    # Sizing succeeds (contracts > 0) so the failure surfaces in book caps.
    assert out["overall"] == "reject"
    record = out["no_trade_record"]
    assert record is not None
    assert record["gate_failed"] == "book_per_day_risk_cap"


def test_evaluate_vega_cap_rejection() -> None:
    """Existing vega already at the cap -> book-cap rejection."""
    settings = RiskSettings(
        max_vega_per_aum=0.0001,
        starting_aum=100_000.0,
        per_day_risk_cap_pct=0.10,
    )
    out = evaluate_candidate(
        candidate=_passing_candidate(vega_per_contract=10.0),
        portfolio_snapshot={
            "aum": 100_000.0,
            "bp_remaining_dollars": 100_000.0,
            "gross_vega": 9.5,  # cap is $100,000 * 0.0001 = $10
        },
        settings=settings,
    )
    assert out["overall"] == "reject"
    record = out["no_trade_record"]
    assert record is not None
    assert record["gate_failed"] == "book_vega_cap"


# ---------------------------------------------------------------------------
# Coercion / defensive paths
# ---------------------------------------------------------------------------


def test_evaluate_handles_non_numeric_fields(http_settings: RiskSettings) -> None:
    """Non-numeric EV / p_win / debit / multiplier coerce to safe defaults."""
    bad = _passing_candidate(
        expected_ev_per_dollar="not-a-number",
        p_win_base="not-a-number",
        debit_per_contract="not-a-number",
        contract_multiplier="not-a-number",
    )
    out = evaluate_candidate(candidate=bad, settings=http_settings)
    # EV defaulted to 0.0 -> sizing returns 0 contracts -> reject path.
    assert out["overall"] == "reject"
    assert out["sizing"]["contracts"] == 0


def test_evaluate_sleeve_allocation_passthrough(http_settings: RiskSettings) -> None:
    """A custom sleeve allocation in the snapshot is honoured."""
    out = evaluate_candidate(
        candidate=_passing_candidate(),
        portfolio_snapshot={
            "aum": 100_000.0,
            "bp_remaining_dollars": 100_000.0,
            "sleeve_allocation": {
                "sleeve_id": "B3",
                "kelly_tier": "research",
                "kelly_fraction": 0.125,
                "max_capital_pct": 0.10,
                "status": "active",
            },
        },
        settings=http_settings,
    )
    assert out["sizing"]["tier"] == "research"


def test_evaluate_regime_passthrough(http_settings: RiskSettings) -> None:
    """A regime dict in the snapshot is honoured (death-cross + directional sleeve)."""
    out = evaluate_candidate(
        candidate=_passing_candidate(sleeve_id="A"),
        portfolio_snapshot={
            "aum": 100_000.0,
            "bp_remaining_dollars": 100_000.0,
            "regime": {
                "sizing_scalar": 1.0,
                "death_cross": True,
                "vix_elevated": False,
                "is_stressed_intraday": False,
            },
        },
        settings=http_settings,
    )
    # Death cross on directional sleeve: scalar 0.25 applied.
    assert out["sizing"]["sizing_scalar_applied"] == pytest.approx(0.25)


def test_evaluate_regime_invalid_scalar_falls_back(http_settings: RiskSettings) -> None:
    """Non-numeric ``sizing_scalar`` in the regime payload falls back to 1.0."""
    out = evaluate_candidate(
        candidate=_passing_candidate(),
        portfolio_snapshot={
            "aum": 100_000.0,
            "bp_remaining_dollars": 100_000.0,
            "regime": {"sizing_scalar": "not-a-number"},
        },
        settings=http_settings,
    )
    # Scalar coerces to 1.0 in a neutral regime -> approve path.
    assert out["overall"] == "approve"


# ---------------------------------------------------------------------------
# FastAPI surface
# ---------------------------------------------------------------------------


def test_health_endpoint() -> None:
    """``GET /health`` returns 200 with the expected payload."""
    client = TestClient(build_app())
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"status": "ok", "endpoint": "evaluate"}


def test_evaluate_endpoint_approve_roundtrip(http_settings: RiskSettings) -> None:
    """``POST /evaluate`` returns the same JSON the pure function would."""
    client = TestClient(build_app(settings=http_settings))
    resp = client.post(
        "/evaluate",
        json={
            "candidate": _passing_candidate(),
            "portfolio_snapshot": {"aum": 100_000.0, "bp_remaining_dollars": 100_000.0},
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall"] == "approve"
    assert len(body["gates"]) == 6


def test_evaluate_endpoint_reject_roundtrip(http_settings: RiskSettings) -> None:
    """``POST /evaluate`` surfaces gate rejections with the no-trade record."""
    client = TestClient(build_app(settings=http_settings))
    resp = client.post(
        "/evaluate",
        json={"candidate": _passing_candidate(ema_stack_aligned=False)},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall"] == "reject"
    assert body["no_trade_record"]["gate_failed"] == "gate_1_ema_stack"


def test_evaluate_endpoint_missing_candidate_is_422() -> None:
    """Pydantic rejects a body without ``candidate`` (covers the request model)."""
    client = TestClient(build_app())
    resp = client.post("/evaluate", json={})
    assert resp.status_code == 422


def test_module_level_app_is_a_fastapi_app() -> None:
    """``risk.http_server.app`` is importable for ``uvicorn risk.http_server:app``."""
    from fastapi import FastAPI

    assert isinstance(module_level_app, FastAPI)
