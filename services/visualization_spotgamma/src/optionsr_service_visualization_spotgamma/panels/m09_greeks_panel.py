"""M09 — Per-ticker Greeks composition (delta/gamma/vega/theta)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import now_utc, to_float
from optionsr_service_visualization_spotgamma.schemas import M09Response
from optionsr_service_visualization_spotgamma.schemas.panels import (
    GreeksAggregate,
    GreeksRow,
)

router = APIRouter(prefix="/panels/m09", tags=["m09"])


@router.get("", response_model=M09Response)
async def greeks_panel(
    ticker: str,
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M09Response:
    payload = await client.greeks(ticker)
    rows = payload if isinstance(payload, list) else payload.get("rows", [])
    parsed: list[GreeksRow] = []
    agg = {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    for entry in rows:
        delta = to_float(entry.get("delta"))
        gamma = to_float(entry.get("gamma"))
        vega = to_float(entry.get("vega"))
        theta = to_float(entry.get("theta"))
        parsed.append(
            GreeksRow(
                expiry=str(entry.get("expiry") or entry.get("expiration") or ""),
                strike=to_float(entry.get("strike")),
                delta=delta,
                gamma=gamma,
                vega=vega,
                theta=theta,
            )
        )
        agg["delta"] += delta
        agg["gamma"] += gamma
        agg["vega"] += vega
        agg["theta"] += theta
    return M09Response(
        panel="M09",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        aggregate=GreeksAggregate(**agg),
        rows=parsed,
        meta={"source": "uw:/api/stock/{ticker}/greeks"},
    )
