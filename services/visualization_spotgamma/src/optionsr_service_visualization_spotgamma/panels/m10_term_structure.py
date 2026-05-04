"""M10 — Term structure curve (ATM IV across tenors)."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import now_utc, to_float
from optionsr_service_visualization_spotgamma.schemas import M10Response
from optionsr_service_visualization_spotgamma.schemas.panels import TermStructurePoint

router = APIRouter(prefix="/panels/m10", tags=["m10"])


def _dte(expiry: str) -> int:
    try:
        d = datetime.fromisoformat(expiry).replace(tzinfo=UTC)
    except ValueError:
        return 0
    delta = d - datetime.now(tz=UTC)
    return max(int(delta.days), 0)


@router.get("", response_model=M10Response)
async def term_structure(
    ticker: str,
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M10Response:
    payload = await client.interpolated_iv(ticker)
    rows = payload if isinstance(payload, list) else payload.get("rows", [])
    by_expiry: dict[str, list[float]] = defaultdict(list)
    for entry in rows:
        exp = str(entry.get("expiry") or entry.get("expiration") or "")
        if not exp:
            continue
        atm_iv = entry.get("atm_iv") or entry.get("iv_atm") or entry.get("iv")
        iv = to_float(atm_iv)
        if iv > 0:
            by_expiry[exp].append(iv)

    points: list[TermStructurePoint] = []
    for exp, ivs in sorted(by_expiry.items()):
        avg = sum(ivs) / len(ivs)
        points.append(TermStructurePoint(expiry=exp, dte=_dte(exp), atm_iv=avg))

    backwardation = False
    if len(points) >= 2:
        backwardation = points[0].atm_iv > points[-1].atm_iv

    return M10Response(
        panel="M10",
        generated_at=now_utc(),
        ticker=ticker.upper(),
        points=points,
        backwardation=backwardation,
        meta={"source": "uw:/api/stock/{ticker}/interpolated-iv"},
    )
