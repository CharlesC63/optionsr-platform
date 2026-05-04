"""M04 — Net premium flow ticks (intraday cumulative net call/put premium)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import (
    now_utc,
    parse_dt,
    to_float,
)
from optionsr_service_visualization_spotgamma.schemas import M04Response
from optionsr_service_visualization_spotgamma.schemas.panels import NetPremiumTick

router = APIRouter(prefix="/panels/m04", tags=["m04"])


@router.get("", response_model=M04Response)
async def net_premium_flow(
    ticker: str,
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M04Response:
    payload = await client.net_prem_ticks(ticker)
    rows = payload if isinstance(payload, list) else payload.get("ticks", [])
    ticks: list[NetPremiumTick] = []
    cum_call = 0.0
    cum_put = 0.0
    for entry in rows:
        ts = parse_dt(entry.get("timestamp") or entry.get("tape_time"))
        if ts is None:
            continue
        call_prem = to_float(entry.get("net_call_premium"))
        put_prem = to_float(entry.get("net_put_premium"))
        cum_call += call_prem
        cum_put += put_prem
        ticks.append(
            NetPremiumTick(
                timestamp=ts,
                net_call_premium=call_prem,
                net_put_premium=put_prem,
                net_premium=call_prem - put_prem,
            )
        )
    return M04Response(
        panel="M04",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        cumulative_net_call_premium=cum_call,
        cumulative_net_put_premium=cum_put,
        ticks=ticks,
        meta={"source": "uw:/api/stock/{ticker}/net-prem-ticks"},
    )
