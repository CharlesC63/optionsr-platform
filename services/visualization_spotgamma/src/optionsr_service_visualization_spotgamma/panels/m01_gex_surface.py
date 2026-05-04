"""M01 — Dealer GEX surface (strike-by-strike).

Source: UW ``/api/stock/{ticker}/spot-exposures/strike``.
"""

from __future__ import annotations

import itertools

from fastapi import APIRouter, Depends
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import now_utc, to_float
from optionsr_service_visualization_spotgamma.schemas import M01Response
from optionsr_service_visualization_spotgamma.schemas.panels import GexStrikeRow

router = APIRouter(prefix="/panels/m01", tags=["m01"])


@router.get("", response_model=M01Response)
async def gex_surface(
    ticker: str,
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M01Response:
    payload = await client.spot_gex_by_strike(ticker)
    raw = payload if isinstance(payload, list) else payload.get("strikes", [])
    rows: list[GexStrikeRow] = []
    for entry in raw:
        strike = to_float(entry.get("strike"))
        call_gex = to_float(
            entry.get("call_gex", entry.get("call_gamma_oi", entry.get("call_gamma")))
        )
        put_gex = to_float(entry.get("put_gex", entry.get("put_gamma_oi", entry.get("put_gamma"))))
        rows.append(
            GexStrikeRow(
                strike=strike,
                call_gex=call_gex,
                put_gex=put_gex,
                net_gex=call_gex - put_gex,
            )
        )
    rows.sort(key=lambda r: r.strike)

    zero_gamma: float | None = None
    for prev, nxt in itertools.pairwise(rows):
        if prev.net_gex == 0:
            zero_gamma = prev.strike
            break
        if prev.net_gex * nxt.net_gex < 0:
            zero_gamma = (prev.strike + nxt.strike) / 2.0
            break

    call_wall = max(rows, key=lambda r: r.call_gex).strike if rows else None
    put_wall = max(rows, key=lambda r: r.put_gex).strike if rows else None

    return M01Response(
        panel="M01",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        rows=rows,
        zero_gamma=zero_gamma,
        call_wall=call_wall,
        put_wall=put_wall,
        meta={"source": "uw:/api/stock/{ticker}/spot-exposures/strike"},
    )
