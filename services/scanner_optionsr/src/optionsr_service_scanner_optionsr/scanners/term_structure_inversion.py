"""Scanner: ``term_structure_inversion`` — front IV > back IV.

Master Plan v2 §5.8 thesis: a positively sloped IV term structure is
the equilibrium; an inversion (front-month richer than back-month)
flags an event premium or short-dated catalyst. Calendar-spread sleeves
favour these names.

Score formula::

    inversion_bps = (front_iv - back_iv) * 1e4   (positive when inverted)
    score         = max(inversion_bps, 0) * (1.0 + 0.5 * front_iv)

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


def _term_structure(payload: Any) -> tuple[float, float] | None:
    """Return ``(front_iv, back_iv)`` from a UW interpolated-IV payload.

    Looks for a ``term_structure`` array (preferred) or a list of
    per-tenor rows with ``dte`` + ``iv``. Returns ``None`` if fewer than
    two distinct tenors are recoverable.
    """
    rows: list[tuple[int, float]] = []
    if isinstance(payload, dict):
        ts = payload.get("term_structure")
        if isinstance(ts, list):
            for r in ts:
                if not isinstance(r, dict):
                    continue
                dte = int(to_float(r.get("dte") or r.get("days_to_expiry"), default=-1.0))
                iv = to_float(r.get("iv") or r.get("atm_iv"))
                if dte >= 0 and iv > 0.0:
                    rows.append((dte, iv))
    if isinstance(payload, list):
        for r in payload:
            if not isinstance(r, dict):
                continue
            dte = int(to_float(r.get("dte") or r.get("days_to_expiry"), default=-1.0))
            iv = to_float(r.get("iv") or r.get("atm_iv"))
            if dte >= 0 and iv > 0.0:
                rows.append((dte, iv))
    if len(rows) < 2:
        return None
    rows.sort(key=lambda t: t[0])
    return rows[0][1], rows[-1][1]


@register
class TermStructureInversionScanner:
    id: ClassVar[str] = "term_structure_inversion"
    title: ClassVar[str] = "IV Term Structure Inversion"
    thesis: ClassVar[str] = (
        "Tickers whose front-month IV exceeds back-month IV — event premium or "
        "short-dated catalyst flags for calendar-spread sleeves per §5.8."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = ("UW /api/stock/{ticker}/interpolated-iv",)
    param_spec: ClassVar[tuple[ParamSpec, ...]] = ()

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        rows: list[tuple[str, float, dict[str, float], dict[str, str]]] = []
        for ticker in ctx.universe:
            try:
                payload = await ctx.uw.interpolated_iv(ticker)
            except Exception:
                continue
            ts = _term_structure(payload)
            if ts is None:
                continue
            front, back = ts
            inversion = front - back
            if inversion <= 0.0:
                continue
            inversion_bps = inversion * 1e4
            score = inversion_bps * (1.0 + 0.5 * front)
            rows.append(
                (
                    ticker,
                    score,
                    {
                        "front_iv": front,
                        "back_iv": back,
                        "inversion_bps": inversion_bps,
                    },
                    {"term_panel": f"/panels/m10?ticker={ticker}"},
                )
            )
        return rank_rows(rows, descending=True)
