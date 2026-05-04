"""Scanner: ``iv_rank_low`` — low IV rank, candidates for long-vol sleeves.

Master Plan v2 §5.8 thesis: low IV rank tickers are cheap-vol
candidates. We rank by ``1 - iv_rank`` and reward names whose put skew
has compressed (call-side complacency).

Score formula::

    score = (1.0 - iv_rank) * (1.0 + 0.25 * max(-put_skew, 0.0))

Data dependency: UW ``/api/stock/{ticker}/interpolated-iv``.
"""

from __future__ import annotations

from typing import ClassVar

from optionsr_service_scanner_optionsr.scanners._helpers import rank_rows
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    register,
)
from optionsr_service_scanner_optionsr.scanners.iv_rank_high import (
    _extract_iv_rank_and_skew,
)
from optionsr_service_scanner_optionsr.schemas import ParamSpec, ScanResult


@register
class IvRankLowScanner:
    id: ClassVar[str] = "iv_rank_low"
    title: ClassVar[str] = "Low IV Rank — Long-Vol Candidates"
    thesis: ClassVar[str] = (
        "Tickers with depressed IV rank and compressed put skew — cheap-vol "
        "candidates for the long-vol sleeves in §5.8."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = ("UW /api/stock/{ticker}/interpolated-iv",)
    param_spec: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec(
            name="max_iv_rank",
            type="float",
            default=0.4,
            description="Ceiling on iv_rank (0..1) to be considered.",
        ),
    )

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        max_rank = float(ctx.params.get("max_iv_rank") or 0.4)
        rows: list[tuple[str, float, dict[str, float], dict[str, str]]] = []
        for ticker in ctx.universe:
            try:
                payload = await ctx.uw.interpolated_iv(ticker)
            except Exception:
                continue
            extracted = _extract_iv_rank_and_skew(payload)
            if extracted is None:
                continue
            iv_rank, put_skew = extracted
            if iv_rank > max_rank:
                continue
            score = (1.0 - iv_rank) * (1.0 + 0.25 * max(-put_skew, 0.0))
            rows.append(
                (
                    ticker,
                    score,
                    {"iv_rank": iv_rank, "put_skew": put_skew},
                    {"iv_panel": f"/panels/m08?ticker={ticker}"},
                )
            )
        return rank_rows(rows, descending=True)
