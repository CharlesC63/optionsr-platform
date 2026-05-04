"""M12 — Politician + insider trade overlay."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.panels._helpers import (
    now_utc,
    to_float,
    to_int,
)
from optionsr_service_visualization_spotgamma.schemas import M12Response
from optionsr_service_visualization_spotgamma.schemas.panels import (
    InsiderTrade,
    PoliticianTrade,
)

router = APIRouter(prefix="/panels/m12", tags=["m12"])


@router.get("", response_model=M12Response)
async def political_insider(
    ticker: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    client: UnusualWhalesClient = Depends(get_uw_client),
) -> M12Response:
    pol_payload = await client.congress_recent_trades(limit=limit)
    ins_payload = await client.insider_transactions(limit=limit)
    pol_rows = pol_payload if isinstance(pol_payload, list) else pol_payload.get("trades", [])
    ins_rows = ins_payload if isinstance(ins_payload, list) else ins_payload.get("trades", [])

    politicians: list[PoliticianTrade] = []
    for entry in pol_rows:
        sym = str(entry.get("ticker", "")).upper()
        if ticker and sym != ticker.upper():
            continue
        politicians.append(
            PoliticianTrade(
                ticker=sym,
                politician=str(entry.get("politician") or entry.get("name") or ""),
                transaction=str(entry.get("transaction") or entry.get("transaction_type") or ""),
                amount=entry.get("amount"),
                transaction_date=entry.get("transaction_date") or entry.get("date"),
            )
        )

    insiders: list[InsiderTrade] = []
    for entry in ins_rows:
        sym = str(entry.get("ticker", "")).upper()
        if ticker and sym != ticker.upper():
            continue
        insiders.append(
            InsiderTrade(
                ticker=sym,
                insider=str(entry.get("insider") or entry.get("name") or ""),
                transaction=str(entry.get("transaction") or entry.get("transaction_type") or ""),
                shares=to_int(entry.get("shares")) if entry.get("shares") is not None else None,
                value=to_float(entry.get("value")) if entry.get("value") is not None else None,
                transaction_date=entry.get("transaction_date") or entry.get("date"),
            )
        )

    return M12Response(
        panel="M12",
        generated_at=now_utc(),
        ticker=ticker.upper() if ticker else None,
        politicians=politicians,
        insiders=insiders,
        meta={
            "sources": [
                "uw:/api/congress/recent-trades",
                "uw:/api/insider/transactions",
            ]
        },
    )
