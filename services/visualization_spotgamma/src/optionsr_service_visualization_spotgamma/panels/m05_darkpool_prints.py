"""M05 — Dark pool prints heatmap."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import (
    now_utc,
    parse_dt,
    to_float,
    to_int,
)
from optionsr_service_visualization_spotgamma.schemas import M05Response
from optionsr_service_visualization_spotgamma.schemas.panels import DarkpoolPrint

router = APIRouter(prefix="/panels/m05", tags=["m05"])


@router.get("", response_model=M05Response)
async def darkpool_prints(
    ticker: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M05Response:
    if ticker:
        payload = await client.darkpool_for_ticker(ticker)
    else:
        payload = await client.darkpool_recent(limit=limit)
    rows = payload if isinstance(payload, list) else payload.get("trades", [])
    prints: list[DarkpoolPrint] = []
    for entry in rows[:limit]:
        ts = parse_dt(entry.get("executed_at") or entry.get("tape_time"))
        if ts is None:
            continue
        price = to_float(entry.get("price"))
        size = to_int(entry.get("size"))
        notional = to_float(entry.get("premium") or entry.get("notional") or price * size)
        prints.append(
            DarkpoolPrint(
                ticker=str(entry.get("ticker", ticker or "")).upper(),
                price=price,
                size=size,
                notional=notional,
                executed_at=ts,
            )
        )
    return M05Response(
        panel="M05",
        generated_at=now_utc(),
        ticker=ticker.upper() if ticker else None,
        prints=prints,
        meta={"source": "uw:/api/darkpool/*"},
    )
