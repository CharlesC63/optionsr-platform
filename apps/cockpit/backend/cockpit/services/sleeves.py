"""Sleeve service — sleeve metadata, per-sleeve PnL, locked params."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from cockpit.aws import dynamodb_resource
from cockpit.config import get_settings
from cockpit.models import Sleeve, SleeveDetail, SleevePnLPoint

ELEVEN_SLEEVES = ["A", "A2", "B1", "B3", "B4", "D", "MR", "QB", "I39", "I78", "0DTE"]


def _f(v: Any, d: float = 0.0) -> float:
    if v is None:
        return d
    if isinstance(v, Decimal):
        return float(v)
    return float(v)


def _parse_dt(v: Any) -> datetime | None:
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            return None
    return None


def _parse_sleeve(item: dict[str, Any]) -> Sleeve:
    return Sleeve(
        sleeve_id=str(item["sleeve_id"]),
        name=str(item.get("name", item["sleeve_id"])),
        status=str(item.get("status", "PAPER")),  # type: ignore[arg-type]
        pnl_today=_f(item.get("pnl_today")),
        pnl_30d=_f(item.get("pnl_30d")),
        open_positions=int(item.get("open_positions", 0)),
        last_signal_at=_parse_dt(item.get("last_signal_at")),
    )


def list_sleeves() -> list[Sleeve]:
    table = dynamodb_resource().Table(get_settings().dynamodb_sleeves_table)
    items = table.scan().get("Items", [])
    by_id = {str(i["sleeve_id"]): _parse_sleeve(i) for i in items}
    # Ensure all 11 sleeves are present even if DynamoDB lacks them.
    out: list[Sleeve] = []
    for sid in ELEVEN_SLEEVES:
        out.append(
            by_id.get(sid)
            or Sleeve(
                sleeve_id=sid,
                name=sid,
                status="HOLD",
                pnl_today=0.0,
                pnl_30d=0.0,
                open_positions=0,
                last_signal_at=None,
            )
        )
    return out


def get_sleeve_detail(sleeve_id: str) -> SleeveDetail | None:
    table = dynamodb_resource().Table(get_settings().dynamodb_sleeves_table)
    resp = table.get_item(Key={"sleeve_id": sleeve_id})
    item = resp.get("Item")
    if not item:
        return None
    base = _parse_sleeve(item)
    raw_series = item.get("pnl_30d_series", []) or []
    series: list[SleevePnLPoint] = []
    cum = 0.0
    for pt in raw_series:
        pnl = _f(pt.get("pnl"))
        cum += pnl
        d = pt.get("date")
        if not isinstance(d, str):
            d = (datetime.now(timezone.utc) - timedelta(days=len(raw_series))).date().isoformat()
        series.append(SleevePnLPoint(date=d, pnl=pnl, cumulative=round(cum, 2)))
    locked = item.get("locked_params", {}) or {}
    locked_clean = {k: (float(v) if isinstance(v, Decimal) else v) for k, v in locked.items()}
    return SleeveDetail(
        **base.model_dump(),
        pnl_30d_series=series,
        gate_pass_rate_30d=_f(item.get("gate_pass_rate_30d")),
        locked_params=locked_clean,
        last_walk_forward_report_key=item.get("last_walk_forward_report_key"),
    )
