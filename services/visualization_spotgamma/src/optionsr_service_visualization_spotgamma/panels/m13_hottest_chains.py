"""M13 — Hottest option chains (volume / unusual activity ranked)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import (
    now_utc,
    to_float,
    to_int,
)
from optionsr_service_visualization_spotgamma.schemas import M13Response
from optionsr_service_visualization_spotgamma.schemas.panels import HotChain

router = APIRouter(prefix="/panels/m13", tags=["m13"])


@router.get("", response_model=M13Response)
async def hottest_chains(
    limit: int = Query(default=25, ge=1, le=200),
    min_premium: int | None = Query(default=None, ge=0),
    min_volume_oi_ratio: float | None = Query(default=None, ge=0.0),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M13Response:
    payload = await client.hottest_chains(
        limit=limit,
        min_premium=min_premium,
        min_volume_oi_ratio=min_volume_oi_ratio,
    )
    rows = payload if isinstance(payload, list) else payload.get("chains", [])
    chains: list[HotChain] = []
    for entry in rows[:limit]:
        chains.append(
            HotChain(
                ticker=str(entry.get("ticker_symbol") or entry.get("ticker") or "").upper(),
                option_symbol=entry.get("option_symbol"),
                total_premium=to_float(entry.get("total_premium")),
                total_volume=to_int(entry.get("total_volume") or entry.get("volume")),
                volume_oi_ratio=(
                    to_float(entry.get("volume_oi_ratio")) if "volume_oi_ratio" in entry else None
                ),
                side=entry.get("type") or entry.get("side"),
            )
        )
    return M13Response(
        panel="M13",
        generated_at=now_utc(),
        chains=chains,
        meta={"source": "uw:/api/screener/option-contracts"},
    )
