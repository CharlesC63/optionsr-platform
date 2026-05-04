"""M02 — Net gamma profile across spot prices ("bowl" framework)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import now_utc, to_float
from optionsr_service_visualization_spotgamma.schemas import M02Response
from optionsr_service_visualization_spotgamma.schemas.panels import NetGammaPoint

router = APIRouter(prefix="/panels/m02", tags=["m02"])


@router.get("", response_model=M02Response)
async def net_gamma_profile(
    ticker: str,
    points: int = Query(default=21, ge=3, le=401),
    band_pct: float = Query(default=0.10, gt=0.0, le=0.5),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M02Response:
    payload = await client.spot_gex_by_strike(ticker)
    rows = payload if isinstance(payload, list) else payload.get("strikes", [])
    parsed: list[tuple[float, float]] = []
    for entry in rows:
        strike = to_float(entry.get("strike"))
        call_gex = to_float(entry.get("call_gex", entry.get("call_gamma_oi", 0.0)))
        put_gex = to_float(entry.get("put_gex", entry.get("put_gamma_oi", 0.0)))
        if strike > 0:
            parsed.append((strike, call_gex - put_gex))

    if not parsed:
        return M02Response(
            panel="M02",
            generated_at=now_utc(),
            ticker=ticker.upper(),
            current_spot=None,
            net_gamma_at_spot=None,
            points=[],
            meta={"source": "uw:/api/stock/{ticker}/spot-exposures/strike"},
        )

    median_strike = sorted(s for s, _ in parsed)[len(parsed) // 2]
    spots: list[float] = []
    for i in range(points):
        frac = (i / (points - 1)) * 2.0 - 1.0  # -1..1
        spots.append(median_strike * (1.0 + band_pct * frac))

    bowl: list[NetGammaPoint] = []
    for spot in spots:
        # Sum net_gex weighted by 1/(strike-spot) proximity (kernel-smoothed).
        total = 0.0
        for strike, net_gex in parsed:
            denom = abs(strike - spot) + 1.0
            total += net_gex / denom
        bowl.append(NetGammaPoint(spot=spot, net_gamma=total))

    net_gamma_at_spot = bowl[len(bowl) // 2].net_gamma
    return M02Response(
        panel="M02",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        current_spot=median_strike,
        net_gamma_at_spot=net_gamma_at_spot,
        points=bowl,
        meta={"source": "uw:/api/stock/{ticker}/spot-exposures/strike"},
    )
