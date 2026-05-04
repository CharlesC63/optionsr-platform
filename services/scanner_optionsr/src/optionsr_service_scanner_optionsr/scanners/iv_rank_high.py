"""Scanner: ``iv_rank_high`` — high IV rank with elevated put skew.

Master Plan v2 §5.8 thesis: when IV rank is high *and* the put-side
skew is elevated, the tape is paying for downside protection — a
classic premium-selling regime (short-vol sleeves) for tickers with
mean-reverting behaviour.

Score formula::

    score = iv_rank * (1.0 + 0.5 * max(put_skew, 0.0))

with ``iv_rank`` and ``put_skew`` both in [0, 1] when normalised.

Data dependency: UW ``/api/stock/{ticker}/interpolated-iv``.
"""

from __future__ import annotations

from typing import Any, ClassVar

from optionsr_service_scanner_optionsr.scanners._helpers import (
    rank_rows,
    to_float,
)
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    register,
)
from optionsr_service_scanner_optionsr.schemas import ParamSpec, ScanResult


def _extract_iv_rank_and_skew(payload: Any) -> tuple[float, float] | None:
    """Pull ``(iv_rank, put_skew)`` out of an interpolated-IV payload.

    UW returns either ``{"iv_rank": ..., "put_skew": ...}`` directly or
    a list of ATM rows. We try both shapes and return ``None`` if we
    cannot recover both numbers.
    """
    if isinstance(payload, dict):
        iv_rank = to_float(payload.get("iv_rank"))
        skew = to_float(payload.get("put_skew") or payload.get("skew"))
        if iv_rank > 0.0:
            # Normalise iv_rank to 0..1 if the API ever returns 0..100.
            if iv_rank > 1.0:
                iv_rank = iv_rank / 100.0
            return iv_rank, skew
        return None
    if isinstance(payload, list) and payload:
        # Pick the row whose ``moneyness`` is closest to 1 (ATM).
        atm = min(
            payload,
            key=lambda r: abs(to_float(r.get("moneyness"), default=1.0) - 1.0),
        )
        if isinstance(atm, dict):
            iv_rank = to_float(atm.get("iv_rank"))
            skew = to_float(atm.get("put_skew") or atm.get("skew"))
            if iv_rank > 1.0:
                iv_rank = iv_rank / 100.0
            return iv_rank, skew
    return None


@register
class IvRankHighScanner:
    id: ClassVar[str] = "iv_rank_high"
    title: ClassVar[str] = "High IV Rank + Put Skew"
    thesis: ClassVar[str] = (
        "Tickers with elevated IV rank and rich put skew — premium-selling regime for "
        "short-vol sleeves per §5.8."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = ("UW /api/stock/{ticker}/interpolated-iv",)
    param_spec: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec(
            name="min_iv_rank",
            type="float",
            default=0.5,
            description="Floor on iv_rank (0..1) to be considered.",
        ),
    )

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        min_rank = float(ctx.params.get("min_iv_rank") or 0.5)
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
            if iv_rank < min_rank:
                continue
            score = iv_rank * (1.0 + 0.5 * max(put_skew, 0.0))
            rows.append(
                (
                    ticker,
                    score,
                    {"iv_rank": iv_rank, "put_skew": put_skew},
                    {"iv_panel": f"/panels/m08?ticker={ticker}"},
                )
            )
        return rank_rows(rows, descending=True)
