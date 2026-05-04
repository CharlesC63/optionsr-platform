"""Scanner: ``unusual_flow`` — top tickers by UW unusual premium.

Master Plan v2 §5.8 thesis: large, ask-side, OTM, opening flow
concentrated in a single ticker is a precondition for short-dated
directional follow-through. We aggregate UW flow alerts by ticker and
rank by total premium with a side-imbalance reward.

Score formula (deterministic)::

    side_imbalance = abs(call_premium - put_premium) / (total_premium + 1)
    score          = total_premium * (1.0 + 0.25 * side_imbalance)

Data dependency: UW ``/api/option-trades/flow-alerts``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import ClassVar

from optionsr_service_scanner_optionsr.scanners._helpers import (
    rank_rows,
    to_float,
)
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    register,
)
from optionsr_service_scanner_optionsr.schemas import ParamSpec, ScanResult


@register
class UnusualFlowScanner:
    id: ClassVar[str] = "unusual_flow"
    title: ClassVar[str] = "Unusual Options Flow"
    thesis: ClassVar[str] = (
        "Tickers ranked by aggregate unusual options premium with a side-imbalance "
        "reward — concentrated, directional whale flow is the strongest short-horizon "
        "signal in §5.8."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = ("UW /api/option-trades/flow-alerts",)
    param_spec: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec(name="limit", type="int", default=200, description="Alert pull size."),
        ParamSpec(
            name="min_premium",
            type="int",
            default=50_000,
            description="Floor on per-alert premium before aggregation.",
        ),
    )

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        limit = int(ctx.params.get("limit") or 200)
        min_premium = int(ctx.params.get("min_premium") or 50_000)
        try:
            payload = await ctx.uw.flow_alerts(limit=limit, min_premium=min_premium)
        except Exception:
            return []
        alerts = payload if isinstance(payload, list) else []

        totals: dict[str, float] = defaultdict(float)
        calls: dict[str, float] = defaultdict(float)
        puts: dict[str, float] = defaultdict(float)
        for alert in alerts:
            ticker = str(alert.get("ticker") or alert.get("ticker_symbol") or "").upper()
            if not ticker:
                continue
            premium = to_float(alert.get("total_premium") or alert.get("premium"))
            side = str(alert.get("type") or alert.get("side") or "").lower()
            totals[ticker] += premium
            if side.startswith("call"):
                calls[ticker] += premium
            elif side.startswith("put"):
                puts[ticker] += premium

        rows: list[tuple[str, float, dict[str, float], dict[str, str]]] = []
        for ticker, total in totals.items():
            if total <= 0.0:
                continue
            imbalance = abs(calls[ticker] - puts[ticker]) / (total + 1.0)
            score = total * (1.0 + 0.25 * imbalance)
            rows.append(
                (
                    ticker,
                    score,
                    {
                        "total_premium": total,
                        "call_premium": calls[ticker],
                        "put_premium": puts[ticker],
                        "side_imbalance": imbalance,
                    },
                    {"flow_panel": f"/panels/m06?ticker={ticker}"},
                )
            )
        return rank_rows(rows, descending=True)
