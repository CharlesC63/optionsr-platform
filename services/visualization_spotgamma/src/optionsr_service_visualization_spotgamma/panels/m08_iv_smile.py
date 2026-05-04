"""M08 — Interpolated IV smile per tenor."""

from __future__ import annotations

from collections import defaultdict

from fastapi import APIRouter, Depends, Query
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import now_utc, to_float
from optionsr_service_visualization_spotgamma.schemas import M08Response
from optionsr_service_visualization_spotgamma.schemas.panels import IVSmile, IVSmilePoint

router = APIRouter(prefix="/panels/m08", tags=["m08"])


@router.get("", response_model=M08Response)
async def iv_smile(
    ticker: str,
    expiry: str | None = Query(default=None),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M08Response:
    payload = await client.interpolated_iv(ticker)
    rows = payload if isinstance(payload, list) else payload.get("rows", [])
    grouped: dict[str, list[IVSmilePoint]] = defaultdict(list)
    for entry in rows:
        exp = str(entry.get("expiry") or entry.get("expiration") or "")
        if not exp:
            continue
        if expiry and exp != expiry:
            continue
        strike = to_float(entry.get("strike"))
        iv = to_float(entry.get("iv") or entry.get("implied_volatility"))
        if strike <= 0 or iv <= 0:
            continue
        grouped[exp].append(IVSmilePoint(strike=strike, iv=iv))

    smiles: list[IVSmile] = []
    for exp, pts in sorted(grouped.items()):
        pts.sort(key=lambda p: p.strike)
        smiles.append(IVSmile(expiry=exp, points=pts))

    return M08Response(
        panel="M08",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        tenor=expiry,
        smiles=smiles,
        meta={"source": "uw:/api/stock/{ticker}/interpolated-iv"},
    )
