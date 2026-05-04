"""M03 — GEX regime indicator (positive / negative / transition)."""

from __future__ import annotations

import itertools

from fastapi import APIRouter, Depends
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import now_utc, to_float
from optionsr_service_visualization_spotgamma.schemas import M03Response

router = APIRouter(prefix="/panels/m03", tags=["m03"])

TRANSITION_BAND = 1.0e8  # |net_gamma| below this is treated as transitional


@router.get("", response_model=M03Response)
async def gex_regime(
    ticker: str,
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M03Response:
    payload = await client.spot_gex_by_strike(ticker)
    rows = payload if isinstance(payload, list) else payload.get("strikes", [])
    parsed: list[tuple[float, float]] = []
    for entry in rows:
        strike = to_float(entry.get("strike"))
        call_gex = to_float(entry.get("call_gex", entry.get("call_gamma_oi", 0.0)))
        put_gex = to_float(entry.get("put_gex", entry.get("put_gamma_oi", 0.0)))
        if strike > 0:
            parsed.append((strike, call_gex - put_gex))

    net_gamma = sum(g for _, g in parsed)
    parsed.sort(key=lambda t: t[0])
    flip: float | None = None
    for prev, nxt in itertools.pairwise(parsed):
        if prev[1] * nxt[1] < 0:
            flip = (prev[0] + nxt[0]) / 2.0
            break
    median_strike = parsed[len(parsed) // 2][0] if parsed else None
    distance = flip - median_strike if (flip is not None and median_strike is not None) else None

    if abs(net_gamma) < TRANSITION_BAND:
        regime = "transition"
    elif net_gamma > 0:
        regime = "positive"
    else:
        regime = "negative"

    return M03Response(
        panel="M03",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        regime=regime,
        net_gamma=net_gamma,
        distance_to_flip=distance,
        meta={"transition_band": TRANSITION_BAND},
    )
