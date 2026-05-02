"""Service-layer tests including caching & decimal handling."""

from cockpit.services import health, hypothesis, orders, overview, positions, research, sleeves


def test_positions_parses_decimals(aws: None) -> None:
    out = positions.list_positions()
    assert all(isinstance(p.entry_price, float) for p in out)


def test_orders_handles_missing_fill(aws: None) -> None:
    # Add an order with no fill
    import boto3
    from decimal import Decimal
    from cockpit.config import get_settings

    s = get_settings()
    res = boto3.resource("dynamodb", region_name=s.aws_region)
    res.Table(s.dynamodb_orders_table).put_item(
        Item={
            "order_id": "ord-nofill",
            "sleeve": "A",
            "symbol": "X",
            "action": "BUY",
            "qty": Decimal("1"),
            "status": "NEW",
            "decision_price": Decimal("50"),
            "submitted_at": "2026-05-02T12:00:00+00:00",
        }
    )
    out = orders.list_orders()
    nofill = next(o for o in out if o.order_id == "ord-nofill")
    assert nofill.fill_price is None
    assert nofill.slippage_bps is None


def test_sleeves_returns_all_eleven(aws: None) -> None:
    out = sleeves.list_sleeves()
    assert {s.sleeve_id for s in out} == set(sleeves.ELEVEN_SLEEVES)


def test_sleeve_detail_cumulative(aws: None) -> None:
    d = sleeves.get_sleeve_detail("A")
    assert d is not None
    assert d.pnl_30d_series[-1].cumulative == 125.0


def test_sleeve_detail_missing(aws: None) -> None:
    assert sleeves.get_sleeve_detail("ZZZ") is None


def test_hypothesis_latest(aws: None) -> None:
    latest = hypothesis.latest_hypothesis_run()
    assert latest is not None
    assert latest.run_id == "hyp-001"


def test_hypothesis_empty_returns_none() -> None:
    # No fixture — wipe table
    import boto3
    from moto import mock_aws
    from cockpit import aws as aws_mod
    from cockpit.config import get_settings

    with mock_aws():
        get_settings.cache_clear()
        aws_mod.reset_clients()
        s = get_settings()
        ddb = boto3.client("dynamodb", region_name=s.aws_region)
        ddb.create_table(
            TableName=s.dynamodb_hypothesis_runs_table,
            KeySchema=[{"AttributeName": "run_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "run_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        assert hypothesis.latest_hypothesis_run() is None
        aws_mod.reset_clients()


def test_health_alarms_cached(aws: None) -> None:
    a = health.alarms()
    b = health.alarms()
    assert a == b


def test_health_modal_queue(aws: None) -> None:
    assert health.modal_queue_depth() == 0


def test_health_disconnects_24h(aws: None) -> None:
    assert health.broker_disconnects_24h() == 0


def test_research_listing(aws: None) -> None:
    items = research.list_artifacts()
    assert len(items) == 1
    assert items[0].key == "sleeves/A/walk_forward.html"


def test_overview_aggregates(aws: None) -> None:
    o = overview.build_overview()
    assert o.broker_connected is True
    assert o.open_position_count == 3
    assert o.feature_flag_writes is False
