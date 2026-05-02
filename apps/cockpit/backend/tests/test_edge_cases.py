"""Cover edge cases — bad data, missing fields, CW failures."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch

import boto3
import pytest

from cockpit import aws as aws_mod
from cockpit.config import get_settings
from cockpit.services import health, hypothesis, orders, positions, research, sleeves


def test_position_handles_nondecimal(aws: None) -> None:
    s = get_settings()
    res = boto3.resource("dynamodb", region_name=s.aws_region)
    res.Table(s.dynamodb_positions_table).put_item(
        Item={
            "position_id": "edge-1",
            "symbol": "X",
            "qty": Decimal("1"),
            "entry_price": Decimal("10"),
            "mark_price": Decimal("10"),
            "unrealized_pnl": Decimal("0"),
            "days_held": Decimal("0"),
            "exit_trigger": "TP",
        }
    )
    out = positions.list_positions()
    assert any(p.position_id == "edge-1" for p in out)


def test_orders_zero_decision_price(aws: None) -> None:
    s = get_settings()
    res = boto3.resource("dynamodb", region_name=s.aws_region)
    res.Table(s.dynamodb_orders_table).put_item(
        Item={
            "order_id": "ord-zero",
            "sleeve": "A",
            "symbol": "X",
            "action": "BUY",
            "qty": Decimal("1"),
            "status": "FILLED",
            "decision_price": Decimal("0"),
            "fill_price": Decimal("10"),
            "submitted_at": "2026-05-02T12:00:00+00:00",
        }
    )
    out = orders.list_orders()
    z = next(o for o in out if o.order_id == "ord-zero")
    assert z.slippage_bps is None


def test_sleeve_detail_no_series(aws: None) -> None:
    s = get_settings()
    res = boto3.resource("dynamodb", region_name=s.aws_region)
    res.Table(s.dynamodb_sleeves_table).put_item(
        Item={
            "sleeve_id": "B1",
            "name": "Sleeve B1",
            "status": "PAPER",
            "pnl_today": Decimal("0"),
            "pnl_30d": Decimal("0"),
            "open_positions": Decimal("0"),
        }
    )
    d = sleeves.get_sleeve_detail("B1")
    assert d is not None
    assert d.pnl_30d_series == []


def test_sleeve_series_missing_date(aws: None) -> None:
    s = get_settings()
    res = boto3.resource("dynamodb", region_name=s.aws_region)
    res.Table(s.dynamodb_sleeves_table).put_item(
        Item={
            "sleeve_id": "D",
            "name": "D",
            "status": "PAPER",
            "pnl_today": Decimal("0"),
            "pnl_30d": Decimal("0"),
            "open_positions": Decimal("0"),
            "pnl_30d_series": [{"pnl": Decimal("10")}],  # no date
        }
    )
    d = sleeves.get_sleeve_detail("D")
    assert d is not None
    assert len(d.pnl_30d_series) == 1


def test_hypothesis_handles_missing_started(aws: None) -> None:
    s = get_settings()
    res = boto3.resource("dynamodb", region_name=s.aws_region)
    res.Table(s.dynamodb_hypothesis_runs_table).put_item(
        Item={
            "run_id": "hyp-bare",
            "status": "RUNNING",
            "gate_verdict": "PENDING",
        }
    )
    out = hypothesis.list_hypothesis_runs()
    assert any(r.run_id == "hyp-bare" for r in out)


def test_health_alarms_handles_failure(aws: None) -> None:
    health.reset_caches()
    fake_cw = MagicMock()
    fake_cw.describe_alarms.side_effect = RuntimeError("throttled")
    with patch("cockpit.services.health.cloudwatch_client", return_value=fake_cw):
        assert health.alarms() == []


def test_health_modal_failure(aws: None) -> None:
    health.reset_caches()
    fake_cw = MagicMock()
    fake_cw.get_metric_statistics.side_effect = RuntimeError("throttled")
    with patch("cockpit.services.health.cloudwatch_client", return_value=fake_cw):
        assert health.modal_queue_depth() == 0


def test_health_disconnect_failure(aws: None) -> None:
    health.reset_caches()
    fake_cw = MagicMock()
    fake_cw.get_metric_statistics.side_effect = RuntimeError("throttled")
    with patch("cockpit.services.health.cloudwatch_client", return_value=fake_cw):
        assert health.broker_disconnects_24h() == 0


def test_health_alarms_with_data(aws: None) -> None:
    health.reset_caches()
    fake_cw = MagicMock()
    fake_cw.describe_alarms.return_value = {
        "MetricAlarms": [
            {
                "AlarmName": "optionsr-foo",
                "StateValue": "ALARM",
                "StateReason": "broke",
                "StateUpdatedTimestamp": datetime.now(timezone.utc),
            }
        ]
    }
    with patch("cockpit.services.health.cloudwatch_client", return_value=fake_cw):
        out = health.alarms()
        assert len(out) == 1
        assert out[0].name == "optionsr-foo"


def test_health_modal_with_data(aws: None) -> None:
    health.reset_caches()
    fake_cw = MagicMock()
    fake_cw.get_metric_statistics.return_value = {"Datapoints": [{"Maximum": 7}]}
    with patch("cockpit.services.health.cloudwatch_client", return_value=fake_cw):
        assert health.modal_queue_depth() == 7


def test_health_disconnect_with_data(aws: None) -> None:
    health.reset_caches()
    fake_cw = MagicMock()
    fake_cw.get_metric_statistics.return_value = {"Datapoints": [{"Sum": 3}, {"Sum": 4}]}
    with patch("cockpit.services.health.cloudwatch_client", return_value=fake_cw):
        assert health.broker_disconnects_24h() == 7


def test_research_no_sleeve_prefix(aws: None) -> None:
    s = get_settings()
    s3 = boto3.client("s3", region_name=s.aws_region)
    s3.put_object(Bucket=s.s3_research_bucket, Key="orphan.txt", Body=b"x")
    items = research.list_artifacts()
    orphan = next(i for i in items if i.key == "orphan.txt")
    assert orphan.sleeve is None


def test_research_fetch_metadata(aws: None) -> None:
    meta = research.fetch_object_metadata("sleeves/A/walk_forward.html")
    assert meta["ContentType"] == "text/html"


def test_aws_module_with_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COCKPIT_AWS_ENDPOINT_URL", "http://localhost:4566")
    get_settings.cache_clear()
    aws_mod.reset_clients()
    try:
        client = aws_mod.s3_client()
        assert client.meta.endpoint_url == "http://localhost:4566"
    finally:
        monkeypatch.delenv("COCKPIT_AWS_ENDPOINT_URL", raising=False)
        get_settings.cache_clear()
        aws_mod.reset_clients()
