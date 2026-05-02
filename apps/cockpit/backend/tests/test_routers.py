"""Router-level contract tests against moto-mocked AWS."""

from fastapi.testclient import TestClient


def test_live(client: TestClient) -> None:
    r = client.get("/api/health/live")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_config(client: TestClient) -> None:
    r = client.get("/api/config")
    body = r.json()
    assert r.status_code == 200
    assert body["feature_flag_writes"] is False


def test_overview(client: TestClient) -> None:
    r = client.get("/api/overview")
    assert r.status_code == 200
    body = r.json()
    assert body["broker_connected"] is True  # execution heartbeat fresh
    assert body["open_position_count"] == 3
    assert body["feature_flag_writes"] is False
    assert len(body["sleeves"]) == 11  # all 11 sleeves listed
    assert any(s["sleeve_id"] == "A" and s["status"] == "ACTIVE" for s in body["sleeves"])


def test_positions(client: TestClient) -> None:
    r = client.get("/api/positions")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 3
    assert {p["symbol"] for p in body} == {"NVDA", "MU", "SPY"}


def test_orders(client: TestClient) -> None:
    r = client.get("/api/orders")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 3
    # slippage computed: (100.05 - 100) / 100 * 10000 = 5 bps
    assert all(o["slippage_bps"] == 5.0 for o in body)
    assert all(o["status"] == "FILLED" for o in body)


def test_orders_limit(client: TestClient) -> None:
    r = client.get("/api/orders?limit=1")
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_sleeves_list(client: TestClient) -> None:
    r = client.get("/api/sleeves")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 11
    a = next(s for s in body if s["sleeve_id"] == "A")
    assert a["status"] == "ACTIVE"


def test_sleeve_detail(client: TestClient) -> None:
    r = client.get("/api/sleeves/A")
    assert r.status_code == 200
    body = r.json()
    assert body["gate_pass_rate_30d"] == 0.85
    assert len(body["pnl_30d_series"]) == 3
    # Cumulative PnL — 100, 50, 125
    assert body["pnl_30d_series"][2]["cumulative"] == 125.0


def test_sleeve_detail_404(client: TestClient) -> None:
    r = client.get("/api/sleeves/Z")
    assert r.status_code == 404


def test_hypothesis(client: TestClient) -> None:
    r = client.get("/api/hypothesis")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 1
    assert body[0]["status"] == "PASSED"
    assert body[0]["gate_verdict"] == "PASS"


def test_health_system(client: TestClient) -> None:
    r = client.get("/api/health/system")
    assert r.status_code == 200
    body = r.json()
    assert len(body["agents"]) == 7  # known agents normalized
    monitor = next(a for a in body["agents"] if a["agent"] == "monitor")
    assert monitor["healthy"] is False  # 2h stale
    execution = next(a for a in body["agents"] if a["agent"] == "execution")
    assert execution["healthy"] is True


def test_research_list(client: TestClient) -> None:
    r = client.get("/api/research")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 1
    assert body[0]["sleeve"] == "A"
    assert body[0]["presigned_url"].startswith("https://")


def test_research_presign(client: TestClient) -> None:
    r = client.get("/api/research/presign", params={"key": "sleeves/A/walk_forward.html"})
    assert r.status_code == 200
    assert "url" in r.json()


def test_admin_kill_switch_disabled(client: TestClient) -> None:
    r = client.post("/api/admin/kill-switch")
    assert r.status_code == 503


def test_admin_flatten_disabled(client: TestClient) -> None:
    r = client.post("/api/admin/flatten-position/pos-0")
    assert r.status_code == 503


def test_admin_pause_disabled(client: TestClient) -> None:
    r = client.post("/api/admin/sleeves/A/pause")
    assert r.status_code == 503
