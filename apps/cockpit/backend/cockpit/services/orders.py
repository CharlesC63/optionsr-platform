"""Order service."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from cockpit.aws import dynamodb_resource
from cockpit.config import get_settings
from cockpit.models import Order


def _to_float(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return float(v)
    return float(v)


def _parse(item: dict[str, Any]) -> Order:
    submitted_raw = item.get("submitted_at")
    submitted = (
        datetime.fromisoformat(submitted_raw)
        if isinstance(submitted_raw, str)
        else datetime.now(timezone.utc)
    )
    decision = _to_float(item.get("decision_price"))
    fill = _to_float(item.get("fill_price"))
    slippage: float | None = None
    if decision and fill and decision != 0:
        slippage = round(((fill - decision) / decision) * 10_000, 2)
    return Order(
        order_id=str(item["order_id"]),
        perm_id=str(item["perm_id"]) if item.get("perm_id") else None,
        sleeve=str(item.get("sleeve", "?")),
        symbol=str(item.get("symbol", "?")),
        action=str(item.get("action", "BUY")),  # type: ignore[arg-type]
        qty=float(_to_float(item.get("qty", 0)) or 0),
        status=str(item.get("status", "NEW")),  # type: ignore[arg-type]
        decision_price=decision,
        fill_price=fill,
        slippage_bps=slippage,
        submitted_at=submitted,
    )


def list_orders(limit: int = 200) -> list[Order]:
    table = dynamodb_resource().Table(get_settings().dynamodb_orders_table)
    items = table.scan().get("Items", [])
    parsed = [_parse(i) for i in items]
    parsed.sort(key=lambda o: o.submitted_at, reverse=True)
    return parsed[:limit]
