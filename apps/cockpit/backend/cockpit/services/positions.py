"""Position service — reads optionsr-positions from DynamoDB."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from cockpit.aws import dynamodb_resource
from cockpit.config import get_settings
from cockpit.models import Position


def _to_float(v: Any) -> float:
    if isinstance(v, Decimal):
        return float(v)
    return float(v) if v is not None else 0.0


def _parse(item: dict[str, Any]) -> Position:
    opened_raw = item.get("opened_at")
    opened = (
        datetime.fromisoformat(opened_raw)
        if isinstance(opened_raw, str)
        else datetime.now(timezone.utc)
    )
    return Position(
        position_id=str(item["position_id"]),
        symbol=str(item["symbol"]),
        sleeve=str(item.get("sleeve", "?")),
        qty=_to_float(item.get("qty", 0)),
        entry_price=_to_float(item.get("entry_price", 0)),
        mark_price=_to_float(item.get("mark_price", 0)),
        unrealized_pnl=_to_float(item.get("unrealized_pnl", 0)),
        days_held=int(item.get("days_held", 0)),
        exit_trigger=str(item.get("exit_trigger", "")),
        opened_at=opened,
    )


def list_positions() -> list[Position]:
    table = dynamodb_resource().Table(get_settings().dynamodb_positions_table)
    items = table.scan().get("Items", [])
    return sorted([_parse(i) for i in items], key=lambda p: p.symbol)
