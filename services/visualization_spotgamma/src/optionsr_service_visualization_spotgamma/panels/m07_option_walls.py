"""M07 — Top 5 call walls and put walls."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import (
    now_utc,
    to_float,
    to_int,
)
from optionsr_service_visualization_spotgamma.schemas import M07Response
from optionsr_service_visualization_spotgamma.schemas.panels import Wall

router = APIRouter(prefix="/panels/m07", tags=["m07"])


@router.get("", response_model=M07Response)
async def option_walls(
    ticker: str,
    top_n: int = Query(default=5, ge=1, le=25),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M07Response:
    payload = await client.option_contracts(ticker)
    rows = payload if isinstance(payload, list) else payload.get("contracts", [])

    call_aggregate: dict[float, tuple[int, float]] = {}
    put_aggregate: dict[float, tuple[int, float]] = {}
    for entry in rows:
        strike = to_float(entry.get("strike"))
        if strike <= 0:
            continue
        oi = to_int(entry.get("open_interest"))
        if oi <= 0:
            continue
        notional = to_float(entry.get("notional", oi * strike * 100.0))
        side = str(entry.get("option_type") or entry.get("type") or "").lower()
        bucket = call_aggregate if side.startswith("c") else put_aggregate
        prev_oi, prev_notional = bucket.get(strike, (0, 0.0))
        bucket[strike] = (prev_oi + oi, prev_notional + notional)

    def _top(bucket: dict[float, tuple[int, float]]) -> list[Wall]:
        items = sorted(bucket.items(), key=lambda kv: kv[1][0], reverse=True)[:top_n]
        return [Wall(strike=k, open_interest=v[0], notional=v[1]) for k, v in items]

    return M07Response(
        panel="M07",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        call_walls=_top(call_aggregate),
        put_walls=_top(put_aggregate),
        meta={"source": "uw:/api/stock/{ticker}/option-contracts", "top_n": top_n},
    )
