"""Scanner: ``regime_aligned`` — tickers whose flow aligns with the broad regime.

Master Plan v2 §5.8 thesis: when the cockpit's regime pill is set to
*risk-on* / *risk-off*, only those names whose own net call/put premium
sign agrees with the regime should be sized up. Discordant names are
filtered out, agreement strength sets the score.

Regime resolution (deterministic):

* ``params['regime']`` overrides if supplied.
* Otherwise the regime is inferred from the broad market-tide row:
  ``risk_on`` if ``net_call_premium > net_put_premium``, else
  ``risk_off``.

Score formula::

    alignment = (net_call - net_put) / (abs(net_call) + abs(net_put) + 1)
    if regime == 'risk_on':  signed_alignment = alignment
    if regime == 'risk_off': signed_alignment = -alignment
    score = max(signed_alignment, 0) * (abs(net_call) + abs(net_put))

Data dependencies: UW ``/api/market/market-tide`` +
``/api/stock/{ticker}/net-prem-ticks``.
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


def _last_premium_pair(payload: Any) -> tuple[float, float] | None:
    """Return ``(net_call_premium, net_put_premium)`` from a tide-style payload."""
    rows = payload if isinstance(payload, list) else None
    if rows is None and isinstance(payload, dict):
        for key in ("ticks", "rows", "results"):
            inner = payload.get(key)
            if isinstance(inner, list):
                rows = inner
                break
    if not rows:
        return None
    last = rows[-1]
    if not isinstance(last, dict):
        return None
    nc = to_float(last.get("net_call_premium"))
    np_ = to_float(last.get("net_put_premium"))
    return nc, np_


@register
class RegimeAlignedScanner:
    id: ClassVar[str] = "regime_aligned"
    title: ClassVar[str] = "Regime-Aligned Flow"
    thesis: ClassVar[str] = (
        "Tickers whose intraday net premium sign agrees with the broad regime pill — "
        "size only on names that confirm the dashboard regime per §5.8."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = (
        "UW /api/market/market-tide",
        "UW /api/stock/{ticker}/net-prem-ticks",
    )
    param_spec: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec(
            name="regime",
            type="str",
            default=None,
            description="Override regime: 'risk_on' or 'risk_off'.",
        ),
    )

    @staticmethod
    def _resolve_regime(market_tide: Any, override: str | None) -> str:
        if override in ("risk_on", "risk_off"):
            return override
        pair = _last_premium_pair(market_tide)
        if pair is None:
            return "risk_on"  # neutral default
        nc, np_ = pair
        return "risk_on" if nc >= np_ else "risk_off"

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        try:
            tide = await ctx.uw.market_tide()
        except Exception:
            tide = None
        regime = self._resolve_regime(tide, ctx.params.get("regime"))

        rows: list[tuple[str, float, dict[str, float], dict[str, str]]] = []
        for ticker in ctx.universe:
            try:
                payload = await ctx.uw.net_prem_ticks(ticker)
            except Exception:
                continue
            pair = _last_premium_pair(payload)
            if pair is None:
                continue
            nc, np_ = pair
            denom = abs(nc) + abs(np_) + 1.0
            alignment = (nc - np_) / denom
            signed = alignment if regime == "risk_on" else -alignment
            if signed <= 0.0:
                continue
            score = signed * (abs(nc) + abs(np_))
            rows.append(
                (
                    ticker,
                    score,
                    {
                        "net_call_premium": nc,
                        "net_put_premium": np_,
                        "alignment": signed,
                    },
                    {"flow_panel": f"/panels/m04?ticker={ticker}"},
                )
            )
        ranked = rank_rows(rows, descending=True)
        # Inject regime into each row's breakdown so the cockpit can show it.
        for r in ranked:
            r.score_breakdown["regime_risk_on"] = 1.0 if regime == "risk_on" else 0.0
        return ranked
