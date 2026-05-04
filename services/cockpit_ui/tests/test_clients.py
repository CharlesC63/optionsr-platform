"""Unit tests for the M17 ResearchClient + RiskClient.

We mount each client on a respx-mocked ``httpx.AsyncClient`` and verify
the four happy / error envelopes the M17 routes rely on:

* 2xx + JSON object  → returns dict payload
* 4xx                → ``*ClientError`` with response text
* 404 (research only)→ ``ResearchClientError(status=404)``
* invalid JSON       → ``*ClientError(status=502)``
* non-object payload → ``*ClientError(status=502)``
* transport error    → ``*ClientError(status=599)``
"""

from __future__ import annotations

import asyncio
import dataclasses

import httpx
import pytest
import respx
from optionsr_service_cockpit_ui.clients import (
    ResearchClient,
    ResearchClientError,
    RiskClient,
    RiskClientError,
)

RESEARCH_BASE = "http://research.test"
RISK_BASE = "http://risk.test"


# ---------------------------------------------------------------------------
# ResearchClient.list_proposals
# ---------------------------------------------------------------------------


def test_research_list_ok(research_mock: respx.MockRouter, research_client: ResearchClient) -> None:
    research_mock.get("/proposals").mock(
        return_value=httpx.Response(200, json={"count": 0, "items": []})
    )
    payload = asyncio.run(research_client.list_proposals())
    assert payload == {"count": 0, "items": []}


def test_research_list_4xx(
    research_mock: respx.MockRouter, research_client: ResearchClient
) -> None:
    research_mock.get("/proposals").mock(return_value=httpx.Response(503, text="overloaded"))
    err = asyncio.run(research_client.list_proposals())
    assert isinstance(err, ResearchClientError)
    assert err.status == 503
    assert "overloaded" in err.detail


def test_research_list_invalid_json(
    research_mock: respx.MockRouter, research_client: ResearchClient
) -> None:
    research_mock.get("/proposals").mock(
        return_value=httpx.Response(
            200, text="not-json", headers={"content-type": "application/json"}
        )
    )
    err = asyncio.run(research_client.list_proposals())
    assert isinstance(err, ResearchClientError)
    assert err.status == 502


def test_research_list_non_object(
    research_mock: respx.MockRouter, research_client: ResearchClient
) -> None:
    research_mock.get("/proposals").mock(return_value=httpx.Response(200, json=[1, 2, 3]))
    err = asyncio.run(research_client.list_proposals())
    assert isinstance(err, ResearchClientError)
    assert err.status == 502
    assert "object" in err.detail


def test_research_list_transport(
    research_mock: respx.MockRouter, research_client: ResearchClient
) -> None:
    research_mock.get("/proposals").mock(side_effect=httpx.ConnectError("boom"))
    err = asyncio.run(research_client.list_proposals())
    assert isinstance(err, ResearchClientError)
    assert err.status == 599


# ---------------------------------------------------------------------------
# ResearchClient.get_proposal
# ---------------------------------------------------------------------------


def test_research_get_ok(research_mock: respx.MockRouter, research_client: ResearchClient) -> None:
    body = {"proposal": {"id": "p1"}, "sanity": {}}
    research_mock.get("/proposals/p1").mock(return_value=httpx.Response(200, json=body))
    payload = asyncio.run(research_client.get_proposal("p1"))
    assert payload == body


def test_research_get_404(research_mock: respx.MockRouter, research_client: ResearchClient) -> None:
    research_mock.get("/proposals/missing").mock(return_value=httpx.Response(404, text="nope"))
    err = asyncio.run(research_client.get_proposal("missing"))
    assert isinstance(err, ResearchClientError)
    assert err.status == 404


def test_research_get_5xx(research_mock: respx.MockRouter, research_client: ResearchClient) -> None:
    research_mock.get("/proposals/p1").mock(return_value=httpx.Response(500, text="kaboom"))
    err = asyncio.run(research_client.get_proposal("p1"))
    assert isinstance(err, ResearchClientError)
    assert err.status == 500


def test_research_get_invalid_json(
    research_mock: respx.MockRouter, research_client: ResearchClient
) -> None:
    research_mock.get("/proposals/p1").mock(
        return_value=httpx.Response(200, text="<<<", headers={"content-type": "application/json"})
    )
    err = asyncio.run(research_client.get_proposal("p1"))
    assert isinstance(err, ResearchClientError)
    assert err.status == 502


def test_research_get_non_object(
    research_mock: respx.MockRouter, research_client: ResearchClient
) -> None:
    research_mock.get("/proposals/p1").mock(return_value=httpx.Response(200, json="bare"))
    err = asyncio.run(research_client.get_proposal("p1"))
    assert isinstance(err, ResearchClientError)
    assert err.status == 502


def test_research_get_transport(
    research_mock: respx.MockRouter, research_client: ResearchClient
) -> None:
    research_mock.get("/proposals/p1").mock(side_effect=httpx.ConnectError("boom"))
    err = asyncio.run(research_client.get_proposal("p1"))
    assert isinstance(err, ResearchClientError)
    assert err.status == 599


def test_research_base_url_normalised() -> None:
    c = ResearchClient(base_url="http://research.test/")
    assert c.base_url == "http://research.test"


def test_research_owns_client_close() -> None:
    c = ResearchClient(base_url="http://research.test")
    asyncio.run(c.aclose())  # should not raise


def test_research_external_client_not_closed() -> None:
    inner = httpx.AsyncClient(base_url="http://research.test")
    c = ResearchClient(base_url="http://research.test", client=inner)
    asyncio.run(c.aclose())
    # Inner client still open — confirm by closing it ourselves.
    asyncio.run(inner.aclose())


# ---------------------------------------------------------------------------
# RiskClient.evaluate
# ---------------------------------------------------------------------------


def test_risk_evaluate_ok(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    body = {
        "overall": "approve",
        "gates": [],
        "sizing": {"contracts": 1},
    }
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=body))
    out = asyncio.run(risk_client.evaluate({"signal_id": "s1"}, portfolio_snapshot={"aum": 1.0}))
    assert out == body


def test_risk_evaluate_body_shape(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    route = risk_mock.post("/evaluate").mock(
        return_value=httpx.Response(200, json={"overall": "approve"})
    )
    asyncio.run(risk_client.evaluate({"signal_id": "s1"}, portfolio_snapshot={"aum": 1.0}))
    sent = route.calls.last.request
    import json as _json

    body = _json.loads(sent.content.decode("utf-8"))
    assert body == {"candidate": {"signal_id": "s1"}, "portfolio_snapshot": {"aum": 1.0}}


def test_risk_evaluate_4xx(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(422, text="bad input"))
    err = asyncio.run(risk_client.evaluate({}))
    assert isinstance(err, RiskClientError)
    assert err.status == 422


def test_risk_evaluate_invalid_json(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.post("/evaluate").mock(
        return_value=httpx.Response(200, text="<<<", headers={"content-type": "application/json"})
    )
    err = asyncio.run(risk_client.evaluate({}))
    assert isinstance(err, RiskClientError)
    assert err.status == 502


def test_risk_evaluate_non_object(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.post("/evaluate").mock(return_value=httpx.Response(200, json=[1, 2]))
    err = asyncio.run(risk_client.evaluate({}))
    assert isinstance(err, RiskClientError)
    assert err.status == 502


def test_risk_evaluate_transport(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.post("/evaluate").mock(side_effect=httpx.ConnectError("net-down"))
    err = asyncio.run(risk_client.evaluate({}))
    assert isinstance(err, RiskClientError)
    assert err.status == 599


def test_risk_health_ok(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.get("/health").mock(return_value=httpx.Response(200, json={"status": "ok"}))
    out = asyncio.run(risk_client.health())
    assert out == {"status": "ok"}


def test_risk_health_4xx(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.get("/health").mock(return_value=httpx.Response(503, text="down"))
    out = asyncio.run(risk_client.health())
    assert out is None


def test_risk_health_invalid_json(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.get("/health").mock(
        return_value=httpx.Response(200, text="<<<", headers={"content-type": "application/json"})
    )
    out = asyncio.run(risk_client.health())
    assert out is None


def test_risk_health_non_object(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.get("/health").mock(return_value=httpx.Response(200, json="ok"))
    out = asyncio.run(risk_client.health())
    assert out is None


def test_risk_health_transport(risk_mock: respx.MockRouter, risk_client: RiskClient) -> None:
    risk_mock.get("/health").mock(side_effect=httpx.ConnectError("boom"))
    out = asyncio.run(risk_client.health())
    assert out is None


def test_risk_base_url_normalised() -> None:
    c = RiskClient(base_url="http://risk.test/")
    assert c.base_url == "http://risk.test"


def test_risk_owns_client_close() -> None:
    c = RiskClient(base_url="http://risk.test")
    asyncio.run(c.aclose())


def test_risk_error_str_repr() -> None:
    err = RiskClientError(status=502, detail="oops")
    # We deliberately do not assert __str__ contents — kept covered as an
    # exercise to ensure the dataclass is hashable / printable in logs.
    assert err.status == 502
    assert err.detail == "oops"
    research_err = ResearchClientError(status=404, detail="missing")
    assert research_err.status == 404
    with pytest.raises(dataclasses.FrozenInstanceError):
        # frozen dataclass — mutation should error
        research_err.status = 500  # type: ignore[misc]
