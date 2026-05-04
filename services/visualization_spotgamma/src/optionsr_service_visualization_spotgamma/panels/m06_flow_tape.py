"""M06 — Options flow tape (live unusual flow alerts)."""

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
from optionsr_service_visualization_spotgamma.schemas import M06Response
from optionsr_service_visualization_spotgamma.schemas.panels import FlowAlert

router = APIRouter(prefix="/panels/m06", tags=["m06"])


@router.get("", response_model=M06Response)
async def flow_tape(
    ticker: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    min_premium: int | None = Query(default=None, ge=0),
    is_otm: bool | None = Query(default=None),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M06Response:
    payload = await client.flow_alerts(
        ticker=ticker, limit=limit, min_premium=min_premium, is_otm=is_otm
    )
    rows = payload if isinstance(payload, list) else payload.get("alerts", [])
    alerts: list[FlowAlert] = []
    for entry in rows[:limit]:
        explicit = entry.get("type") or entry.get("side")
        if explicit:
            side = str(explicit).lower()
        elif entry.get("is_call") is not None or entry.get("is_put") is not None:
            side = "call" if entry.get("is_call") else "put"
        else:
            side = "call"
        if side not in {"call", "put"}:
            side = "call"
        alerts.append(
            FlowAlert(
                ticker=str(entry.get("ticker", ticker or "")).upper(),
                option_symbol=entry.get("option_symbol"),
                side=side,
                aggressor=entry.get("aggressor"),
                sweep=bool(entry.get("is_sweep", entry.get("sweep", False))),
                multi_leg=bool(entry.get("multi_leg", entry.get("is_multileg", False))),
                total_premium=to_float(entry.get("total_premium")),
                total_size=to_int(entry.get("total_size", entry.get("size", 0))),
                executed_at=parse_dt(entry.get("executed_at") or entry.get("created_at")),
            )
        )
    return M06Response(
        panel="M06",
        generated_at=now_utc(),
        ticker=ticker.upper() if ticker else None,
        alerts=alerts,
        meta={"source": "uw:/api/option-trades/flow-alerts"},
    )
