"""DynamoDB and S3 IO for the Hypothesis Agent.

`optionsr-hypothesis-runs` table — PK=run_id (S), sort=created_at (S).
A row with run_id="PAUSE" is the manual override switch.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any

import boto3

from optionsr_hypothesis.models import RunRecord, utc_now_iso

logger = logging.getLogger(__name__)

PAUSE_PK = "PAUSE"
DEFAULT_TABLE = "optionsr-hypothesis-runs"


class HypothesisState:
    """Thin wrapper over DynamoDB + S3 used by the nightly loop."""

    def __init__(
        self,
        table_name: str = DEFAULT_TABLE,
        *,
        dynamodb_resource: Any | None = None,
        s3_client: Any | None = None,
        artifact_bucket: str = "optionsr-research-artifacts",
    ) -> None:
        self.table_name = table_name
        self.artifact_bucket = artifact_bucket
        self._ddb = dynamodb_resource or boto3.resource("dynamodb")
        self._table = self._ddb.Table(table_name)
        self._s3 = s3_client or boto3.client("s3")

    # ---- pause flag --------------------------------------------------------

    def is_paused(self) -> bool:
        try:
            resp = self._table.get_item(
                Key={"run_id": PAUSE_PK, "created_at": "flag"}
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("pause flag read failed: %s — defaulting to PAUSED", exc)
            return True
        item = resp.get("Item")
        if not item:
            return False
        return bool(item.get("paused", False))

    def set_paused(self, paused: bool, *, reason: str = "") -> None:
        self._table.put_item(
            Item={
                "run_id": PAUSE_PK,
                "created_at": "flag",
                "paused": paused,
                "reason": reason,
                "updated_at": utc_now_iso(),
            }
        )

    # ---- audit trail -------------------------------------------------------

    def append_run(self, record: RunRecord) -> None:
        # DynamoDB rejects raw floats; round-trip via Decimal.
        from decimal import Decimal

        item = json.loads(record.model_dump_json(), parse_float=Decimal)
        self._table.put_item(Item=item)

    def recent_history(self, *, days: int = 30) -> list[RunRecord]:
        resp = self._table.scan(
            FilterExpression="attribute_not_exists(paused) AND run_id <> :p",
            ExpressionAttributeValues={":p": PAUSE_PK},
        )
        items = resp.get("Items", [])
        records: list[RunRecord] = []
        for item in items:
            try:
                records.append(RunRecord(**item))
            except Exception as exc:  # noqa: BLE001
                logger.warning("skipping malformed history row: %s", exc)
        records.sort(key=lambda r: r.created_at, reverse=True)
        return records[: max(days, 1) * 8]

    # ---- artifact storage --------------------------------------------------

    def write_artifact(self, key: str, body: bytes, *, content_type: str = "application/json") -> str:
        self._s3.put_object(
            Bucket=self.artifact_bucket,
            Key=key,
            Body=body,
            ContentType=content_type,
        )
        return f"s3://{self.artifact_bucket}/{key}"


def write_jsonl(records: Iterable[dict[str, Any]]) -> bytes:
    return ("\n".join(json.dumps(r, sort_keys=True) for r in records) + "\n").encode()
