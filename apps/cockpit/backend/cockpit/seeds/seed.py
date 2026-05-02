"""Populate LocalStack DynamoDB + S3 with realistic fixtures for local dev.

Usage:
    COCKPIT_AWS_ENDPOINT_URL=http://localhost:4566 python -m cockpit.seeds.seed
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

from cockpit.config import get_settings
from cockpit.services.health import AGENT_NAMES
from cockpit.services.sleeves import ELEVEN_SLEEVES

random.seed(42)


def _kwargs(s: Any) -> dict[str, Any]:
    k = {"region_name": s.aws_region}
    if s.aws_endpoint_url:
        k["endpoint_url"] = s.aws_endpoint_url
    return k


TABLE_DEFS = [
    ("dynamodb_positions_table", "position_id"),
    ("dynamodb_orders_table", "order_id"),
    ("dynamodb_hypothesis_runs_table", "run_id"),
    ("dynamodb_sleeves_table", "sleeve_id"),
    ("dynamodb_heartbeats_table", "agent"),
]


def ensure_tables(ddb: Any, s: Any) -> None:
    for attr, key in TABLE_DEFS:
        name = getattr(s, attr)
        try:
            ddb.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "ResourceInUseException":
                raise


def ensure_bucket(s3c: Any, bucket: str) -> None:
    try:
        s3c.create_bucket(Bucket=bucket)
    except ClientError as e:
        if e.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise


def _now(offset_min: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=offset_min)).isoformat()


def _d(v: float) -> Decimal:
    return Decimal(str(round(v, 4)))


def seed_positions(table: Any) -> int:
    symbols = ["NVDA", "MU", "GOOGL", "SPY", "QQQ", "AAPL", "META"]
    sleeves = ["A", "B1", "D", "B3", "MR"]
    n = 0
    for i, sym in enumerate(symbols):
        entry = round(100 + random.uniform(-30, 80), 2)
        mark = round(entry * (1 + random.uniform(-0.05, 0.08)), 2)
        qty = random.choice([1, 2, 3, 5])
        table.put_item(
            Item={
                "position_id": f"pos-{i:04d}",
                "symbol": sym,
                "sleeve": sleeves[i % len(sleeves)],
                "qty": Decimal(str(qty)),
                "entry_price": _d(entry),
                "mark_price": _d(mark),
                "unrealized_pnl": _d((mark - entry) * qty * 100),
                "days_held": Decimal(str(random.randint(1, 21))),
                "exit_trigger": random.choice(["TP", "SL", "TIME", "REGIME"]),
                "opened_at": _now(-random.randint(60, 60 * 24 * 21)),
            }
        )
        n += 1
    return n


def seed_orders(table: Any) -> int:
    n = 0
    for i in range(40):
        decision = round(50 + random.uniform(-10, 40), 2)
        slip = random.uniform(-0.0015, 0.0015)
        fill = round(decision * (1 + slip), 2) if random.random() > 0.1 else None
        table.put_item(
            Item={
                "order_id": f"ord-{i:05d}",
                "perm_id": str(1_000_000 + i) if random.random() > 0.2 else None,
                "sleeve": random.choice(["A", "B1", "D", "MR", "B3"]),
                "symbol": random.choice(["NVDA", "MU", "GOOGL", "SPY", "QQQ"]),
                "action": random.choice(["BUY", "SELL"]),
                "qty": Decimal(str(random.choice([1, 2, 3, 5]))),
                "status": random.choice(
                    ["FILLED", "FILLED", "FILLED", "NEW", "CANCELLED", "PARTIAL"]
                ),
                "decision_price": _d(decision),
                "fill_price": _d(fill) if fill is not None else None,
                "submitted_at": _now(-random.randint(0, 60 * 24 * 7)),
            }
        )
        n += 1
    return n


def seed_sleeves(table: Any) -> int:
    statuses = {"A": "ACTIVE", "B1": "PAPER", "D": "PAPER"}
    for sid in ELEVEN_SLEEVES:
        series = []
        for d in range(30):
            series.append(
                {
                    "date": (datetime.now(timezone.utc) - timedelta(days=29 - d)).date().isoformat(),
                    "pnl": _d(random.uniform(-300, 500)),
                }
            )
        table.put_item(
            Item={
                "sleeve_id": sid,
                "name": f"Sleeve {sid}",
                "status": statuses.get(sid, "HOLD"),
                "pnl_today": _d(random.uniform(-200, 400)),
                "pnl_30d": _d(random.uniform(-500, 4000)),
                "open_positions": Decimal(str(random.randint(0, 4))),
                "last_signal_at": _now(-random.randint(0, 60 * 24)),
                "pnl_30d_series": series,
                "gate_pass_rate_30d": _d(random.uniform(0.6, 0.95)),
                "locked_params": {
                    "kelly_fraction": _d(0.125),
                    "max_position_pct": _d(0.05),
                    "barrier_tp_atr": _d(2.5),
                    "lookback_set": "ensemble-4",
                },
                "last_walk_forward_report_key": f"sleeves/{sid}/walk_forward_2026_05_01.html",
            }
        )
    return len(ELEVEN_SLEEVES)


def seed_hypothesis(table: Any) -> int:
    for i in range(8):
        verdict = random.choice(["PASS", "FAIL", "PENDING"])
        status = (
            "PASSED" if verdict == "PASS" else ("FAILED" if verdict == "FAIL" else "RUNNING")
        )
        table.put_item(
            Item={
                "run_id": f"hyp-2026-05-{i:02d}",
                "started_at": _now(-i * 60 * 24),
                "finished_at": _now(-i * 60 * 24 + 90) if status != "RUNNING" else None,
                "status": status,
                "sleeves_touched": random.sample(ELEVEN_SLEEVES, k=random.randint(1, 3)),
                "params_changed": {
                    "A": {"barrier_tp_atr": _d(2.5)},
                    "B1": {"rsi2_threshold": Decimal("15")},
                },
                "gate_verdict": verdict,
                "pr_url": f"https://github.com/CharlesC63/optionsr-platform/pull/{20 + i}",
            }
        )
    return 8


def seed_heartbeats(table: Any) -> int:
    now = datetime.now(timezone.utc)
    for i, name in enumerate(AGENT_NAMES):
        # All agents healthy (very recent) for seed.
        table.put_item(
            Item={
                "agent": name,
                "last_seen": (now - timedelta(seconds=10 + i * 5)).isoformat(),
                "error_count_1h": Decimal(str(random.randint(0, 2))),
            }
        )
    return len(AGENT_NAMES)


def seed_s3(s3c: Any, bucket: str) -> int:
    n = 0
    for sid in ELEVEN_SLEEVES[:6]:
        body = json.dumps({"sleeve": sid, "report": "stub walk-forward report"}).encode()
        s3c.put_object(
            Bucket=bucket,
            Key=f"sleeves/{sid}/walk_forward_2026_05_01.html",
            Body=body,
            ContentType="text/html",
        )
        n += 1
    return n


def main() -> None:
    s = get_settings()
    ddb = boto3.client("dynamodb", **_kwargs(s))
    res = boto3.resource("dynamodb", **_kwargs(s))
    s3c = boto3.client("s3", **_kwargs(s))

    ensure_tables(ddb, s)
    ensure_bucket(s3c, s.s3_research_bucket)

    counts = {
        "positions": seed_positions(res.Table(s.dynamodb_positions_table)),
        "orders": seed_orders(res.Table(s.dynamodb_orders_table)),
        "sleeves": seed_sleeves(res.Table(s.dynamodb_sleeves_table)),
        "hypothesis_runs": seed_hypothesis(res.Table(s.dynamodb_hypothesis_runs_table)),
        "heartbeats": seed_heartbeats(res.Table(s.dynamodb_heartbeats_table)),
        "s3_artifacts": seed_s3(s3c, s.s3_research_bucket),
    }
    print("Seeded:", json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
