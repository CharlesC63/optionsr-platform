"""M11 — Market tide (broad market sentiment composite)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import (
    now_utc,
    parse_dt,
    to_float,
)
from optionsr_service_visualization_spotgamma.schemas import M11Response
from optionsr_service_visualization_spotgamma.schemas.panels import MarketTidePoint

router = APIRouter(prefix="/panels/m11", tags=["m11"])


@router.get("", response_model=M11Response)
async def market_tide(
    interval_5m: bool = Query(default=False),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M11Response:
    payload = await client.market_tide(interval_5m=interval_5m)
    rows = payload if isinstance(payload, list) else payload.get("rows", [])
    points: list[MarketTidePoint] = []
    for entry in rows:
        ts = parse_dt(entry.get("timestamp") or entry.get("ts"))
        if ts is None:
            continue
        points.append(
            MarketTidePoint(
                timestamp=ts,
                net_call_premium=to_float(entry.get("net_call_premium")),
                net_put_premium=to_float(entry.get("net_put_premium")),
                net_volume=to_float(entry.get("net_volume")) if "net_volume" in entry else None,
            )
        )
    return M11Response(
        panel="M11",
        generated_at=now_utc(),
        points=points,
        meta={"source": "uw:/api/market/market-tide", "interval_5m": interval_5m},
    )
