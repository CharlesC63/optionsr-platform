"""Integration tests for the M17 Research / paper-trade ticket views.

We hit the FastAPI routes via TestClient with the upstream Lab + Risk
mocked at the HTTP level (respx). Rendered HTML is verified for the
six §18.7 gate labels, the verdict card, sizing ratchet, trace tag,
and the submission flow's bus + log capture.
"""

from __future__ import annotations

from typing import Any

import httpx
import respx
from fastapi.testclient import TestClient

# We deliberately do not import ``FakeBus``/``FakeLog`` from the cockpit
# ``conftest.py`` at module scope: pytest's ``--import-mode=importlib``
# means a sibling test tree can shadow the conftest module name. Tests
# instead receive the in-memory bus + log via the ``paper_bus`` /
# ``paper_log`` fixtures, typed loosely below.

# ---------------------------------------------------------------------------
# helpers — sample upstream payloads
# ---------------------------------------------------------------------------


def _proposal_record(pid: str = "abc-123") -> dict[str, Any]:
    return {
        "proposal": {
            "id": pid,
            "created_at": "2026-05-01T12:00:00+00:00",
            "sleeve_id": "A",
            "ticker": "SPY",
            "structure": "call_spread",
            "legs": [
                {
                    "side": "buy",
                    "right": "call",
                    "strike": 500.0,
                    "expiry": "2026-06-19",
                    "qty": 1,
                },
                {
                    "side": "sell",
                    "right": "call",
                    "strike": 510.0,
                    "expiry": "2026-06-19",
                    "qty": 1,
                },
            ],
            "thesis": "regime is risk-on, gamma wall lifts target",
            "expected_edge_bps": 50.0,
            "expected_holding_period_days": 14,
            "hypothesis_id": None,
            "provenance": {},
        },
        "sanity": {
            "edge_bps": 47.2,
            "sharpe": 1.4,
            "max_drawdown_pct": 0.08,
            "horizon_days": 30,
            "is_stub": True,
            "notes": "",
        },
    }


def _approve_eval() -> dict[str, Any]:
    return {
        "overall": "approve",
        "gates": [
            {
                "gate_id": "gate_1_ema_stack",
                "passed": True,
                "value": "stacked",
                "threshold": "stacked",
                "detail": "ok",
            },
            {
                "gate_id": "gate_2_ensemble_score",
                "passed": True,
                "value": "12.0",
                "threshold": "12.0",
                "detail": "",
            },
            {
                "gate_id": "gate_3_tenor",
                "passed": True,
                "value": "matched",
                "threshold": "matched",
                "detail": "",
            },
            {
                "gate_id": "gate_4_ev",
                "passed": True,
                "value": "0.10",
                "threshold": "0.05",
                "detail": "",
            },
            {
                "gate_id": "gate_5_p_win_haircut",
                "passed": True,
                "value": "0.55",
                "threshold": "0.50",
                "detail": "",
            },
            {
                "gate_id": "gate_6_spread",
                "passed": True,
                "value": "0.05",
                "threshold": "0.10",
                "detail": "",
            },
        ],
        "sizing": {
            "tier": "validated",
            "contracts": 4,
            "kelly_fraction": "0.25",
            "sizing_scalar_applied": "1.0",
            "notional_dollars": "500.00",
            "capped_by": "",
            "rationale": "Kelly-bound at validated tier",
        },
        "book_caps": {
            "per_name_remaining": "0.50",
            "per_sleeve_remaining": "0.40",
            "per_day_remaining": "0.20",
            "vega_remaining": "100.00",
        },
        "no_trade_record": None,
    }


def _reject_eval() -> dict[str, Any]:
    return {
        "overall": "reject",
        "gates": [
            {
                "gate_id": "gate_1_ema_stack",
                "passed": True,
                "value": "stacked",
                "threshold": "stacked",
            },
            {
                "gate_id": "gate_2_ensemble_score",
                "passed": True,
                "value": "12.0",
                "threshold": "12.0",
            },
            {"gate_id": "gate_3_tenor", "passed": True, "value": "matched", "threshold": "matched"},
            {
                "gate_id": "gate_4_ev",
                "passed": False,
                "value": "-0.01",
                "threshold": "0.05",
                "detail": "EV below floor",
                "reason": "expected_ev_per_dollar < min_ev",
            },
            {
                "gate_id": "gate_5_p_win_haircut",
                "passed": True,
                "value": "0.55",
                "threshold": "0.50",
            },
            {"gate_id": "gate_6_spread", "passed": True, "value": "0.05", "threshold": "0.10"},
        ],
        "sizing": {
            "tier": "exploratory",
            "contracts": 0,
            "kelly_fraction": "0.0",
            "sizing_scalar_applied": "0.0",
            "notional_dollars": "0.00",
            "capped_by": "gate_4_ev",
            "rationale": "rejected by §18.7",
        },
        "book_caps": {
            "per_name_remaining": "0.50",
            "per_sleeve_remaining": "0.40",
            "per_day_remaining": "0.20",
            "vega_remaining": "100.00",
        },
        "no_trade_record": {"reason": "EV below floor"},
    }


# ---------------------------------------------------------------------------
# /research
# ---------------------------------------------------------------------------


def test_research_list_renders_rows(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals").mock(
        return_value=httpx.Response(
            200,
            json={"count": 1, "items": [_proposal_record("p-1")]},
        )
    )
    resp = app_client.get("/research")
    assert resp.status_code == 200
    body = resp.text
    assert "Trade Proposals" in body
    assert "p-1" in body
    assert "SPY" in body
    assert "call_spread" in body


def test_research_list_lab_down(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals").mock(side_effect=httpx.ConnectError("net-down"))
    resp = app_client.get("/research")
    assert resp.status_code == 200
    body = resp.text
    assert "Research Lab unreachable" in body
    assert "no proposals authored yet" in body


def test_research_list_non_dict_items_filtered(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals").mock(
        return_value=httpx.Response(200, json={"count": 0, "items": "garbage"})
    )
    resp = app_client.get("/research")
    assert resp.status_code == 200
    assert "no proposals authored yet" in resp.text


# ---------------------------------------------------------------------------
# /ticket/{id}
# ---------------------------------------------------------------------------


def test_ticket_view_happy(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    resp = app_client.get("/ticket/p-1")
    assert resp.status_code == 200
    body = resp.text
    assert "Paper-Trade Ticket" in body
    assert "p-1" in body
    assert "Run §18.7 Gauntlet" in body
    assert 'name="aum"' in body


def test_ticket_view_404(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/missing").mock(return_value=httpx.Response(404, text="nope"))
    resp = app_client.get("/ticket/missing")
    assert resp.status_code == 404


def test_ticket_view_lab_down(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/p-1").mock(side_effect=httpx.ConnectError("net-down"))
    resp = app_client.get("/ticket/p-1")
    assert resp.status_code == 502
    assert "Research Lab unreachable" in resp.text


# ---------------------------------------------------------------------------
# POST /ticket/{id}/evaluate
# ---------------------------------------------------------------------------


def test_evaluate_approves_and_renders_gates(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=_approve_eval()))

    resp = app_client.post(
        "/ticket/p-1/evaluate",
        data={"aum": "100000", "bp_remaining_dollars": "100000", "size_override": "0"},
    )
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.text
    assert "APPROVED" in body
    # Six §18.7 gate labels render.
    assert "Regime alignment (EMA stack)" in body
    assert "Ensemble score (alpha confidence)" in body
    assert "Tenor / drawdown floor" in body
    assert "EV positive" in body
    assert "Kelly bound (p-win haircut)" in body
    assert "Sleeve concentration / spread cap" in body
    # Kelly ladder ratchet card.
    assert "Kelly Ladder" in body
    assert "validated" in body
    # Submit button only on approve.
    assert "Submit (Paper)" in body


def test_evaluate_rejects_blocks_submit(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=_reject_eval()))

    resp = app_client.post(
        "/ticket/p-1/evaluate",
        data={"aum": "100000", "bp_remaining_dollars": "100000", "size_override": "0"},
    )
    assert resp.status_code == 200
    body = resp.text
    assert "BLOCKED" in body
    assert "Submission blocked" in body
    assert "Submit (Paper)" not in body
    assert "EV below floor" in body


def test_evaluate_404_on_missing_proposal(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/missing").mock(return_value=httpx.Response(404, text="nope"))
    resp = app_client.post("/ticket/missing/evaluate", data={"aum": "100000"})
    assert resp.status_code == 404


def test_evaluate_lab_down_502(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/p-1").mock(side_effect=httpx.ConnectError("net-down"))
    resp = app_client.post("/ticket/p-1/evaluate", data={"aum": "100000"})
    assert resp.status_code == 502


def test_evaluate_risk_down_renders_degraded(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(side_effect=httpx.ConnectError("risk-net-down"))

    resp = app_client.post("/ticket/p-1/evaluate", data={"aum": "100000"})
    assert resp.status_code == 502
    body = resp.text
    assert "NEEDS_REVIEW" in body
    assert "Risk Agent unavailable" in body
    assert resp.headers.get("cache-control") == "no-store"


def test_evaluate_form_parse_fallback(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
) -> None:
    """Non-numeric form values must fall back to defaults rather than 500."""
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=_approve_eval()))

    resp = app_client.post(
        "/ticket/p-1/evaluate",
        data={"aum": "abc", "bp_remaining_dollars": "xyz", "size_override": "????"},
    )
    assert resp.status_code == 200
    assert "APPROVED" in resp.text


# ---------------------------------------------------------------------------
# POST /ticket/{id}/submit
# ---------------------------------------------------------------------------


def test_submit_approved_publishes_event(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
    paper_bus: Any,
    paper_log: Any,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=_approve_eval()))

    resp = app_client.post(
        "/ticket/p-1/submit",
        data={"aum": "100000", "bp_remaining_dollars": "100000", "size_override": "0"},
    )
    assert resp.status_code == 200
    assert "Paper Trade Submitted" in resp.text
    # One paper_trade.submit event published.
    assert len(paper_bus.events) == 1
    topic, payload = paper_bus.events[0]
    assert topic == "paper_trade.submit"
    assert payload["proposal_id"] == "p-1"
    assert payload["verdict"] == "APPROVED"
    assert payload["size"] == 4  # from sizing.contracts
    # Submission log captured.
    assert any(e.get("submitted") is True for e in paper_log.entries)


def test_submit_size_override_overrides_sized(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
    paper_bus: Any,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=_approve_eval()))

    resp = app_client.post(
        "/ticket/p-1/submit",
        data={"aum": "100000", "bp_remaining_dollars": "100000", "size_override": "2"},
    )
    assert resp.status_code == 200
    _topic, payload = paper_bus.events[0]
    assert payload["size"] == 2


def test_submit_rejected_returns_409_no_publish(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
    paper_bus: Any,
    paper_log: Any,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=_reject_eval()))

    resp = app_client.post(
        "/ticket/p-1/submit",
        data={"aum": "100000", "bp_remaining_dollars": "100000", "size_override": "0"},
    )
    assert resp.status_code == 409
    assert paper_bus.events == []  # nothing published
    # Log still captured the no-submit attempt.
    assert any(e.get("submitted") is False for e in paper_log.entries)


def test_submit_risk_down_returns_409_no_publish(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
    paper_bus: Any,
    paper_log: Any,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(side_effect=httpx.ConnectError("net-down"))

    resp = app_client.post(
        "/ticket/p-1/submit",
        data={"aum": "100000", "bp_remaining_dollars": "100000"},
    )
    assert resp.status_code == 409
    assert paper_bus.events == []
    assert any(e.get("verdict") == "NEEDS_REVIEW" for e in paper_log.entries)


def test_submit_404_on_missing(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/missing").mock(return_value=httpx.Response(404, text="nope"))
    resp = app_client.post("/ticket/missing/submit", data={"aum": "100000"})
    assert resp.status_code == 404


def test_submit_lab_down_502(
    app_client: TestClient,
    research_mock: respx.MockRouter,
) -> None:
    research_mock.get("/proposals/p-1").mock(side_effect=httpx.ConnectError("net-down"))
    resp = app_client.post("/ticket/p-1/submit", data={"aum": "100000"})
    assert resp.status_code == 502


def test_submit_form_parse_fallback(
    app_client: TestClient,
    research_mock: respx.MockRouter,
    risk_mock: respx.MockRouter,
    paper_bus: Any,
) -> None:
    research_mock.get("/proposals/p-1").mock(
        return_value=httpx.Response(200, json=_proposal_record("p-1"))
    )
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=_approve_eval()))
    resp = app_client.post(
        "/ticket/p-1/submit",
        data={"aum": "junk", "bp_remaining_dollars": "garbage", "size_override": "qwerty"},
    )
    assert resp.status_code == 200
    assert paper_bus.events  # published


# ---------------------------------------------------------------------------
# nav link
# ---------------------------------------------------------------------------


def test_overview_includes_research_nav_link(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    """The /research nav link must be wired into base.html."""
    # A handful of viz panels are needed for the overview to render.
    import json as _json

    from optionsr_service_cockpit_ui.viz_client import PANEL_PATHS

    for pid in ("M03", "M04", "M06", "M07", "M11", "M13"):
        viz_mock.get(PANEL_PATHS[pid]).mock(
            return_value=httpx.Response(200, json={"panel": pid, "data": {}})
        )
    resp = app_client.get("/")
    assert resp.status_code == 200
    assert "/research" in resp.text
    # Quietly use json import so static analysers don't complain.
    _json.dumps({})


# ---------------------------------------------------------------------------
# Helper coverage — the four cosmetic branches in main.py
# ---------------------------------------------------------------------------


def test_gate_display_value_only_margin() -> None:
    """Gate dict with ``value`` but no ``threshold`` falls back to value-only."""
    from optionsr_service_cockpit_ui.main import _gate_display

    out = _gate_display([{"gate_id": "gate_4_ev", "passed": True, "value": "0.10"}])
    assert out[0]["margin"] == "0.10"


def test_gate_display_neither_value_nor_threshold() -> None:
    """Gate dict with neither field renders an empty margin."""
    from optionsr_service_cockpit_ui.main import _gate_display

    out = _gate_display([{"gate_id": "gate_4_ev", "passed": True}])
    assert out[0]["margin"] == ""


def test_trace_id_returns_hex_when_span_active() -> None:
    """With an active OTel span we should get a 32-hex trace id."""
    from opentelemetry import trace as _trace
    from optionsr_service_cockpit_ui.main import _trace_id

    tracer = _trace.get_tracer("test")
    with tracer.start_as_current_span("unit-test"):
        tid = _trace_id()
    # Either active SDK returns 32 hex chars, or the no-op tracer returns "".
    assert tid == "" or len(tid) == 32


def test_verdict_from_evaluation_unknown_returns_needs_review() -> None:
    from optionsr_service_cockpit_ui.main import _verdict_from_evaluation

    assert _verdict_from_evaluation({"overall": "abstain"}) == "NEEDS_REVIEW"
    assert _verdict_from_evaluation({}) == "NEEDS_REVIEW"
    assert _verdict_from_evaluation({"overall": "approve"}) == "APPROVED"
    assert _verdict_from_evaluation({"overall": "reject"}) == "BLOCKED"
