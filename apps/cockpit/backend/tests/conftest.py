"""Test fixtures — moto-mocked AWS, seeded DynamoDB, FastAPI client."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

# Force creds before any boto3 import that might cache them.
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_SESSION_TOKEN", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ["COCKPIT_AUTH_DISABLED"] = "true"
os.environ["COCKPIT_FEATURE_FLAG_WRITES"] = "false"

from cockpit import aws as aws_mod  # noqa: E402
from cockpit.config import get_settings  # noqa: E402
from cockpit.main import create_app  # noqa: E402
from cockpit.services import health as health_service  # noqa: E402


def _now(offset_min: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=offset_min)).isoformat()


@pytest.fixture
def aws() -> Iterator[None]:
    with mock_aws():
        get_settings.cache_clear()
        aws_mod.reset_clients()
        health_service.reset_caches()
        s = get_settings()

        ddb = boto3.client("dynamodb", region_name=s.aws_region)
        for name, key in [
            (s.dynamodb_positions_table, "position_id"),
            (s.dynamodb_orders_table, "order_id"),
            (s.dynamodb_hypothesis_runs_table, "run_id"),
            (s.dynamodb_sleeves_table, "sleeve_id"),
            (s.dynamodb_heartbeats_table, "agent"),
        ]:
            ddb.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )

        s3 = boto3.client("s3", region_name=s.aws_region)
        s3.create_bucket(Bucket=s.s3_research_bucket)

        res = boto3.resource("dynamodb", region_name=s.aws_region)

        # Seed positions
        ptable = res.Table(s.dynamodb_positions_table)
        for i, sym in enumerate(["NVDA", "MU", "SPY"]):
            ptable.put_item(
                Item={
                    "position_id": f"pos-{i}",
                    "symbol": sym,
                    "sleeve": "A",
                    "qty": Decimal("2"),
                    "entry_price": Decimal("100.00"),
                    "mark_price": Decimal(str(100 + i)),
                    "unrealized_pnl": Decimal(str(i * 200)),
                    "days_held": Decimal("3"),
                    "exit_trigger": "TP",
                    "opened_at": _now(-60),
                }
            )

        # Seed orders
        otable = res.Table(s.dynamodb_orders_table)
        for i in range(3):
            otable.put_item(
                Item={
                    "order_id": f"ord-{i}",
                    "perm_id": str(1000 + i),
                    "sleeve": "A",
                    "symbol": "NVDA",
                    "action": "BUY",
                    "qty": Decimal("1"),
                    "status": "FILLED",
                    "decision_price": Decimal("100.00"),
                    "fill_price": Decimal("100.05"),
                    "submitted_at": _now(-i * 60),
                }
            )

        # Seed sleeves (A active)
        stable = res.Table(s.dynamodb_sleeves_table)
        stable.put_item(
            Item={
                "sleeve_id": "A",
                "name": "Sleeve A",
                "status": "ACTIVE",
                "pnl_today": Decimal("125.50"),
                "pnl_30d": Decimal("3200.00"),
                "open_positions": Decimal("3"),
                "last_signal_at": _now(-30),
                "pnl_30d_series": [
                    {"date": "2026-04-01", "pnl": Decimal("100")},
                    {"date": "2026-04-02", "pnl": Decimal("-50")},
                    {"date": "2026-04-03", "pnl": Decimal("75")},
                ],
                "gate_pass_rate_30d": Decimal("0.85"),
                "locked_params": {"kelly_fraction": Decimal("0.125"), "set": "ensemble-4"},
                "last_walk_forward_report_key": "sleeves/A/walk_forward.html",
            }
        )

        # Seed hypothesis runs
        htable = res.Table(s.dynamodb_hypothesis_runs_table)
        htable.put_item(
            Item={
                "run_id": "hyp-001",
                "started_at": _now(-120),
                "finished_at": _now(-60),
                "status": "PASSED",
                "sleeves_touched": ["A", "B1"],
                "params_changed": {"A": {"barrier_tp_atr": Decimal("2.5")}},
                "gate_verdict": "PASS",
                "pr_url": "https://github.com/x/y/pull/42",
            }
        )

        # Seed heartbeats — execution healthy
        hb = res.Table(s.dynamodb_heartbeats_table)
        for i, name in enumerate(["orchestrator", "execution", "risk"]):
            hb.put_item(
                Item={
                    "agent": name,
                    "last_seen": _now(0),
                    "error_count_1h": Decimal(str(i)),
                }
            )
        # One stale agent
        hb.put_item(
            Item={
                "agent": "monitor",
                "last_seen": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
                "error_count_1h": Decimal("5"),
            }
        )

        # Seed S3 artifact
        s3.put_object(
            Bucket=s.s3_research_bucket,
            Key="sleeves/A/walk_forward.html",
            Body=b"<html>report</html>",
            ContentType="text/html",
        )

        yield
        aws_mod.reset_clients()
        health_service.reset_caches()


@pytest.fixture
def client(aws: None) -> TestClient:
    return TestClient(create_app())
