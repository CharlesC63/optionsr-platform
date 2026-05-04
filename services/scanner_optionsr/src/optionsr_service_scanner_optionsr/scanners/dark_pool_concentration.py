"""Scanner: ``dark_pool_concentration`` — large off-exchange prints.

Master Plan v2 §5.8 thesis: institutional accumulation/distribution
shows up first as concentrated dark pool prints. We aggregate notional
($) per ticker from the recent dark pool tape and reward concentration
into a small number of large prints (median print size as a multiplier).

Score formula::

    notional        = sum(price * size) over prints in window
    concentration   = max_print_notional / (notional + 1)
    score           = notional * (1.0 + 0.5 * concentration)

Data dependency: UW ``/api/darkpool/recent``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import ClassVar

from optionsr_service_scanner_optionsr.scanners._helpers import (
    rank_rows,
    to_float,
    to_int,
)
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    register,
)
from optionsr_service_scanner_optionsr.schemas import ParamSpec, ScanResult


@register
class DarkPoolConcentrationScanner:
    id: ClassVar[str] = "dark_pool_concentration"
    title: ClassVar[str] = "Dark Pool Concentration"
    thesis: ClassVar[str] = (
        "Tickers with the largest concentrated off-exchange prints — institutional "
        "accumulation / distribution candidates per §5.8."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = ("UW /api/darkpool/recent",)
    param_spec: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec(name="limit", type="int", default=500, description="Print pull size."),
    )

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        limit = int(ctx.params.get("limit") or 500)
        try:
            payload = await ctx.uw.darkpool_recent(limit=limit)
        except Exception:
            return []
        prints = payload if isinstance(payload, list) else []

        notionals: dict[str, float] = defaultdict(float)
        max_print: dict[str, float] = defaultdict(float)
        counts: dict[str, int] = defaultdict(int)
        for prn in prints:
            ticker = str(prn.get("ticker") or prn.get("ticker_symbol") or "").upper()
            if not ticker:
                continue
            price = to_float(prn.get("price"))
            size = to_int(prn.get("size") or prn.get("volume"))
            if price <= 0.0 or size <= 0:
                continue
            value = price * size
            notionals[ticker] += value
            counts[ticker] += 1
            if value > max_print[ticker]:
                max_print[ticker] = value

        rows: list[tuple[str, float, dict[str, float], dict[str, str]]] = []
        for ticker, notional in notionals.items():
            concentration = max_print[ticker] / (notional + 1.0)
            score = notional * (1.0 + 0.5 * concentration)
            rows.append(
                (
                    ticker,
                    score,
                    {
                        "notional_usd": notional,
                        "max_print_usd": max_print[ticker],
                        "concentration": concentration,
                        "print_count": float(counts[ticker]),
                    },
                    {"darkpool_panel": f"/panels/m05?ticker={ticker}"},
                )
            )
        return rank_rows(rows, descending=True)
